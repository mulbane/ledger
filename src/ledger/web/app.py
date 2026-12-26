"""The board: today, projects, standups, time and settings, per client.

Pages need a signed-in user (`auth_mode` local or oidc; see web/auth.py). Forms change only the
owner's own records and must come from the board's pages (`auth.actor`). The activity endpoints
take an API token.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from urllib.parse import quote, unquote, urlencode
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from markupsafe import Markup, escape
from sqlalchemy import select
from starlette.concurrency import run_in_threadpool

from .. import (
    __version__,
    config,
    connect,
    service,
    sessions,
    spent,
    sso,
    timetrack,
    tokens,
    tracker,
    work,
)
from ..config import settings
from ..db import reachable, reading, session
from ..models import ActivityEvent, Handoff, TimeEntry
from ..rules import short_title, with_names
from ..sources import claude_code, codex
from . import auth

templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


def _tz() -> ZoneInfo:
    return ZoneInfo(settings().timezone)


def _when(dt, with_date: bool = True) -> str:
    """A time as it's read: local, 12-hour ("Jan 15, 10:42am")."""
    if dt is None:
        return ""
    local = dt.astimezone(_tz())
    t = local.strftime("%-I:%M%p").lower()
    return f"{local.strftime('%b %-d')}, {t}" if with_date else t


def _clock(when) -> str:
    return when.astimezone(_tz()).strftime("%-I:%M%p").lower()


def _state_class(state: str | None) -> str:
    """A ticket state as its badge's class: lower case, dashes for spaces ("waiting-on-pr")."""
    return "-".join((state or "").lower().split())


def _hhmm(when) -> str:
    return when.astimezone(_tz()).strftime("%H:%M")


def _ago(when, now=None) -> str:
    """How long ago, in a few words: "3m", "2h", "4d"."""
    if not when:
        return ""
    secs = ((now or datetime.now(UTC)) - when).total_seconds()
    if secs < 3600:
        return f"{max(1, int(secs // 60))}m"
    if secs < 86400:
        return f"{int(secs // 3600)}h"
    return f"{int(secs // 86400)}d"


templates.env.filters["when"] = _when
templates.env.filters["clock"] = _clock
templates.env.filters["hhmm"] = _hhmm
templates.env.filters["stclass"] = _state_class
templates.env.filters["shown"] = tokens.shown
templates.env.filters["ago"] = _ago
templates.env.filters["short_title"] = lambda t: short_title(t, settings().title_words)


def _bold(text) -> Markup:
    """Standup text with **bold** shown as bold; everything else escaped."""
    safe = str(escape(text or ""))
    return Markup(re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", safe))


templates.env.filters["bold"] = _bold


def _named(text, client) -> str:
    """Standup text with names next to roles, when the client's people list is on."""
    if not text or not client:
        return text or ""
    with reading() as db:
        people = service.people_shown(db, client)
    return with_names(text, people) if people else text


templates.env.filters["named"] = _named


def _named_in(text, project) -> str:
    """Like `named`, for text that belongs to a project (a question's who-to-ask)."""
    if not text or not project:
        return text or ""
    with reading() as db:
        try:
            client = service.find(db, project).client
        except LookupError:
            return text
    return _named(text, client)


templates.env.filters["named_in"] = _named_in
templates.env.globals["settings"] = settings
templates.env.globals["ALL"] = timetrack.ALL

app = FastAPI(title="ledger", docs_url=None, redoc_url=None, openapi_url=None)
app.middleware("http")(auth.middleware)
app.get("/login", response_class=HTMLResponse)(auth.login_page)
app.post("/login")(auth.login_submit)
app.post("/logout")(auth.logout)
app.get("/setup", response_class=HTMLResponse)(auth.setup_page)
app.post("/setup")(auth.setup_submit)
app.get("/auth/login")(auth.oidc_login)
app.get("/auth/callback")(auth.oidc_callback)
app.get("/auth/logout")(auth.logout)
app.get("/auth/signed-out", response_class=HTMLResponse)(auth.signed_out)


#: The tab icon: a bold L on bright green, so the tab is easy to find among others at 16px.
#: With a red dot while something needs you, so it shows from any other tab.
FAVICON = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
    '<rect width="32" height="32" rx="7" fill="#0e9f6e"/>'
    '<path d="M11 6.5V25h12" fill="none" stroke="#fff" stroke-width="5.5"/>{dot}</svg>'
)
FAVICON_DOT = '<circle cx="25.5" cy="6.5" r="6" fill="#e5484d" stroke="#fff" stroke-width="1.8"/>'


@app.get("/favicon.svg")
@app.get("/favicon.ico")
def favicon(dot: str = ""):
    """Open without sign-in, like the sign-in page that shows it; cached for a day. `?dot=1`
    is the same icon with the red dot: pages ask for it when something needs you, so the icon
    itself says nothing to anyone who isn't signed in."""
    svg = FAVICON.format(dot=FAVICON_DOT if dot else "")
    return Response(
        svg, media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=86400"}
    )


@app.get("/healthz", response_class=PlainTextResponse)
def healthz():
    """Up and able to read its database; 503 otherwise, so probes and compose notice. Asks on a
    connection of its own, so pages using every pooled one don't make it look down (#70)."""
    if not reachable():
        return PlainTextResponse("database unavailable", status_code=503)
    return "ok"


#: Pages that keep themselves current (reload every minute while in view, never mid-typing).
#: Settings doesn't: a token is shown there once.
REFRESHING = {"home", "projects", "project", "standups", "time"}


def _page(request: Request, template: str, **ctx):
    if request.method == "GET":  # a reload must never resend a form
        ctx.setdefault("refresh", ctx.get("page") in REFRESHING)
    else:
        ctx["refresh"] = False
    ctx.setdefault("needs_you", _needs_you(ctx.get("client")))
    ctx.setdefault("note", request.query_params.get("note", ""))  # what was just done, or why not
    ctx.setdefault("setup", _client_setup(ctx.get("client")))
    if ctx.get("client_names"):
        with reading() as db:
            ctx.setdefault(
                "client_parents", {n: service.parent_of(db, n) for n in ctx["client_names"]}
            )
    resp = templates.TemplateResponse(request, template, ctx)
    # #14: remember the client picked in this browser, so pages open on it next time.
    picked = request.query_params.get("client")
    if request.method == "GET" and picked and ctx.get("client"):
        resp.set_cookie(
            CLIENT_COOKIE,
            quote(ctx["client"]),
            max_age=365 * 24 * 3600,
            httponly=True,
            samesite="lax",
            secure=settings().board_url.startswith("https://"),
        )
    return resp


def _waiting(client: str | None = None) -> dict:
    """What waits on the user, for a client (and its sub-clients), or every client on All: the
    one source for the number beside Today and the Needs you card, so they always agree.
    Decisions to post, time sessions suggested (and the first day with some), people sessions
    suggested, and, on All or with a single client, folders with activity in the last week that
    match no project (and the last day with some); with `unentered_days` set, days with time
    not entered in a client's time tracker yet."""
    from sqlalchemy import func, select

    from ..models import ActivityEvent, Decision, TimeEntry

    tz = _tz()
    with reading() as db:
        names = _client_names(db)
        everyone = not client or client == timetrack.ALL
        mine = list(service.projects(db)) if everyone else timetrack.mine(db, client)
        ids = [p.id for p in mine] or [0]
        proposed = (TimeEntry.proposed.is_(True), TimeEntry.project_id.in_(ids))
        times, first = db.execute(
            select(func.count(TimeEntry.id), func.min(TimeEntry.start)).where(*proposed)
        ).one()
        folders, last = 0, None
        if everyone or len(names) == 1:
            folders, last = db.execute(
                select(
                    func.count(func.distinct(ActivityEvent.dir)), func.max(ActivityEvent.at)
                ).where(
                    ActivityEvent.project_id.is_(None),
                    ActivityEvent.at >= datetime.now(UTC) - timedelta(days=7),
                )
            ).one()
        listed = names if everyone else [client, *service.sub_clients(db, client)]
        return {
            "decisions": db.scalar(
                select(func.count(Decision.id)).where(
                    Decision.posted_at.is_(None), Decision.project_id.in_(ids)
                )
            ),
            "people": [
                {**x, "client": n}
                for n in listed
                for x in service.people(db, n)["people"]
                if x["status"] == "pending"
            ],
            "time": times,
            "time_day": _local_day(first, tz),
            "folders": folders,
            "folder_day": _local_day(last, tz),
            "unentered": timetrack.unentered(db, timetrack.ALL if everyone else client),
        }


def _local_day(at, tz) -> date | None:
    if at is None:
        return None
    return (at if at.tzinfo else at.replace(tzinfo=UTC)).astimezone(tz).date()


def _needs_you(client: str | None = None) -> dict | None:
    """The number beside Today and what it stands for, in words. Never fails a page."""
    try:
        w = _waiting(client)
    except Exception:
        return None
    parts = [
        (w["decisions"], "decision to post to your tracker", "decisions to post to your tracker"),
        (
            w["time"],
            "suggested time entry to keep or drop",
            "suggested time entries to keep or drop",
        ),
        (len(w["people"]), "suggested person to confirm", "suggested people to confirm"),
        (w["folders"], "folder not matched to a project", "folders not matched to a project"),
        (
            sum(not u["changed"] for u in w["unentered"]),
            "day not entered in your time tracker",
            "days not entered in your time tracker",
        ),
        (
            sum(u["changed"] for u in w["unentered"]),
            "day changed since it was entered in your time tracker",
            "days changed since they were entered in your time tracker",
        ),
    ]
    says = [f"{n} {one if n == 1 else many}" for n, one, many in parts if n]
    return {"count": sum(n for n, *_ in parts), "says": says} if says else None


async def _form(request: Request) -> dict:
    from urllib.parse import parse_qs

    raw = parse_qs((await request.body()).decode(), keep_blank_values=True)
    return {k: v[0] for k, v in raw.items()}


def _back_to_page(f: dict, default: str, note: str) -> RedirectResponse:
    """After a dialog's form: back to the page it was opened on (a path on this site), with the
    note, else to `default`."""
    target = f.get("next") or ""
    if not target.startswith("/") or target.startswith("//"):
        target = default
    target = re.sub(r"([?&])note=[^&#]*&?", r"\1", target).rstrip("?&")
    sep = "&" if "?" in target else "?"
    return RedirectResponse(f"{target}{sep}{urlencode({'note': note})}", 303)


def _client_setup(client: str | None) -> dict | None:
    """What a client's dialogs show (#settings in place): its tracker, where it sits, its
    standups, tickets. None for All or no client."""
    if not client or client in (timetrack.ALL, timetrack.NO_CLIENT):
        return None
    with reading() as db:
        if not timetrack.mine(db, client):
            return None
        return {
            "client": client,
            "tracker": tracker.get(db, client),
            "branch_tickets": service.branch_tickets(db, client),
            "parent": service.parent_of(db, client),
            "subs": service.sub_clients(db, client),
            "standup_days": sorted(service.standup_weekdays(db, client)),
            "schedule": service.standup_schedule(db, client),
            "people": service.people(db, client),
            "update_reminder": sessions.reminder_time(db, client),
            "weekdays": service.WEEKDAYS,
            "projects": [p.name for p in timetrack.mine(db, client) if (p.client or "") == client],
            "others": [c for c in _client_names(db) if c not in (client, timetrack.NO_CLIENT)],
        }


def _client_names(db) -> list[str]:
    """Clients for the chips: alphabetical, each sub-client right after the client it's part of."""
    names = sorted({p.client or timetrack.NO_CLIENT for p in service.projects(db)})
    out = []
    for n in names:
        if service.parent_of(db, n) in names:
            continue
        out.append(n)
        out += [s for s in service.sub_clients(db, n) if s in names]
    return out + [n for n in names if n not in out]


CLIENT_COOKIE = "ledger_client"


def _pick_client(request: Request, db, *, allow_all: bool = False) -> tuple[str | None, list[str]]:
    """The client a page is about: the one asked for (`?client=`), else the last one picked in
    this browser, else the client of the most recent session activity, else the first.
    Today, Time and the week may show every client at once (`?client=All clients`, offered
    when there's more than one)."""
    names = _client_names(db)
    lower = {n.lower(): n for n in names}
    candidates = [
        (request.query_params.get("client") or "").strip(),
        unquote(request.cookies.get(CLIENT_COOKIE, "")).strip(),
    ]
    for wanted in candidates:
        if not wanted:
            continue
        if wanted.lower() == timetrack.ALL.lower():
            if allow_all and len(names) > 1:
                return timetrack.ALL, names
            continue
        if wanted.lower() in lower:
            return lower[wanted.lower()], names
    recent = _recent_client(db)
    return (recent if recent in names else (names[0] if names else None)), names


def _recent_client(db) -> str | None:
    """The client of the most recent session activity on any project."""
    from ..models import Project

    row = db.execute(
        select(Project.client)
        .join(ActivityEvent, ActivityEvent.project_id == Project.id)
        .order_by(ActivityEvent.at.desc())
        .limit(1)
    ).first()
    if row is None:
        return None
    return row[0] or timetrack.NO_CLIENT


def _day(value: str | None) -> date:
    if value:
        try:
            return date.fromisoformat(value)
        except ValueError:
            raise HTTPException(404, "Not a date") from None
    return datetime.now(_tz()).date()


def _back(path: str, client: str, note: str) -> RedirectResponse:
    return RedirectResponse(f"{path}?client={quote(client or '')}&note={quote(note)}", 303)


# ---- today ------------------------------------------------------------------------------


@app.get("/c/{name}")
def client_home(request: Request, name: str):
    """A client's own address: Ledger opened on that client (and remembered, like picking it)."""
    with session() as db:
        names = {n.lower(): n for n in _client_names(db)}
    found = names.get(unquote(name).strip().lower())
    if not found:
        raise HTTPException(404, "No such client.")
    return RedirectResponse("/?" + urlencode({"client": found}), 303)


@app.get("/", response_class=HTMLResponse)
def home(request: Request, day: str | None = None):
    """What you're on now, today so far, what's next, and the standup. Refreshes itself.
    `?day=YYYY-MM-DD` shows an earlier day: what moved, its time, and its saved standup."""
    tz = _tz()
    now = datetime.now(UTC)
    today = now.astimezone(tz).date()
    if day:
        d = _day(day)
        if d < today:
            return _past_day(request, d, today, now, tz)
    with session() as db:
        chosen, names = _pick_client(request, db, allow_all=True)
        c = None
        projs = timetrack.mine(db, chosen)
        if projs:
            ids = [p.id for p in projs]
            pname = {p.id: p.name for p in projs}
            title = work.titles(db, ids)
            v = timetrack.day(db, chosen, today)
            spent = dict(v["totals"])
            tix = [t for t in work.tickets(db, ids) if t["state"] != "done"]
            last = db.scalars(
                select(ActivityEvent)
                .where(ActivityEvent.project_id.in_(ids))
                .order_by(ActivityEvent.at.desc())
                .limit(1)
            ).first()
            current = None
            if last:
                tid = last.tracker_id
                current = {
                    "tracker_id": tid,
                    "title": title.get((last.project_id, tid)) if tid else None,
                    "project": pname[last.project_id],
                    "at": last.at,
                    "active": now - last.at <= timedelta(minutes=settings().idle_minutes),
                    "today": spent.get((pname[last.project_id], tid), 0),
                }
            timeline = [
                {
                    **r,
                    "title": title.get((r["project_id"], r["tracker_id"]))
                    if r["tracker_id"]
                    else None,
                }
                for r in v["rows"]
            ]
            questions = work.open_questions(db, ids)
            asks: dict[str, list] = {}
            for q in questions:
                if q["tracker_id"]:
                    asks.setdefault(q["tracker_id"], []).append(q)
            now_tid = current["tracker_id"] if current else None
            order = [
                ("approved", "Approved: merge it, or ask a session to with your OK"),
                ("in review", "Follow up on the review"),
                ("needs re-approval", "Ask for a re-approval"),
                ("waiting on PR", "Goes up once the other PR merges"),
                ("blocked", "Chase what's blocking it"),
                ("in progress", "Carry on"),
                ("started", "Carry on"),
                ("todo", "Up next"),
                ("merged into parent", "Waits on its parent"),
            ]
            focus = []
            lines = work.latest_lines(db, ids)
            pid = {name: i for i, name in pname.items()}
            for st, what in order:
                for t in tix:
                    if t["state"] == st and t["tracker_id"] != now_tid:
                        line = lines.get((pid.get(t["project"]), t["tracker_id"]), {})
                        if st == "approved":
                            what_now = what  # the suggestion comes first
                        elif st == "merged into parent":
                            what_now = (
                                f"Waits on {t.get('parent') or 'its parent'}: done when it lands"
                            )
                        else:
                            what_now = line.get("next") or what
                        focus.append(
                            {
                                **t,
                                "what": what_now,
                                "asks": asks.get(t["tracker_id"], []),
                            }
                        )
            if not focus and not tix:
                # A client that doesn't work in tickets: what's next is each project's next step.
                for p in sorted(projs, key=lambda p: (p.priority, p.name)):
                    if p.next_step:
                        focus.append(
                            {
                                "tracker_id": None,
                                "title": p.name,
                                "what": p.next_step,
                                "state": "",
                                "project": p.name,
                                "since": p.next_step_set_at or p.created_at,
                                "asks": [],
                                "href": f"/projects/{quote(p.name)}",
                            }
                        )
            # Standups are per client: none on the All view.
            todays = (
                work.todays_notes(db, chosen)
                if chosen not in (timetrack.NO_CLIENT, timetrack.ALL)
                else None
            )
            before = work.is_standup_day(today, db, chosen) and now < work.cutoff(today, db, chosen)
            focus_ids = {t["tracker_id"] for t in focus}
            c = {
                "name": chosen,
                "now": current,
                "timeline": timeline,
                "today_minutes": v["minutes"],
                "by_client": v["by_client"],
                "focus": focus,
                # A standup card for a client that works in tickets, has notes, or has standup
                # days of its own (a weekly meeting, say).
                "todays": todays
                if todays and (work.has_standup(db, chosen) or todays.get("state") == "saved")
                else None,
                "notes": todays.get("notes") if todays else None,
                "standup_open": before,
                # When the meeting is: the draft (or saved notes) update until then.
                "meeting": work.cutoff(today, db, chosen)
                if chosen not in (timetrack.NO_CLIENT, timetrack.ALL)
                else None,
                "decisions": work.unposted(db, ids),
                "questions": questions,
                "loose_questions": [
                    q for q in questions if not q["tracker_id"] or q["tracker_id"] not in focus_ids
                ],
                "waiting": _waiting(chosen),
                "updates": _updates(db, chosen, today),
            }
        return _page(
            request,
            "home.html",
            page="home",
            c=c,
            today=today,
            now=now,
            client=chosen,
            client_names=names,
            refresh=True,
            tz=tz,
            past=None,
            real_today=today,
            prev_day=today - timedelta(days=1),
            next_day=None,
        )


def _updates(db, client: str | None, d: date) -> list[dict]:
    """The day's end-of-session updates, as they're pasted."""
    return [
        {"client": u.client, "text": sessions.for_people(db, u), "at": u.saved_at}
        for u in sessions.updates(db, client, d)
    ]


def _past_day(request: Request, d: date, today: date, now: datetime, tz):
    """An earlier day on the Today page: what moved, the time, and the standup saved for it."""
    from ..models import StandupNote

    start, end = timetrack.day_bounds(d)
    with session() as db:
        chosen, names = _pick_client(request, db, allow_all=True)
        projs = timetrack.mine(db, chosen)
        ids = [p.id for p in projs]
        title = work.titles(db, ids)
        v = timetrack.day(db, chosen, d)
        moved = [
            {
                "tracker_id": h.tracker_id,
                "title": title.get((h.project_id, h.tracker_id)),
                "state": h.state,
                "project": h.project.name,
                "at": h.created_at,
            }
            for h in db.scalars(
                select(Handoff)
                .where(Handoff.project_id.in_(ids or [0]), Handoff.created_at >= start)
                .where(Handoff.created_at < end)
                .order_by(Handoff.created_at)
            )
        ]
        notes = db.scalar(
            select(StandupNote).where(StandupNote.client == chosen, StandupNote.day == d)
        )
        timeline = [
            {
                **r,
                "title": title.get((r["project_id"], r["tracker_id"])) if r["tracker_id"] else None,
            }
            for r in v["rows"]
        ]
        return _page(
            request,
            "home.html",
            page="home",
            past={
                "moved": moved,
                "notes": notes,
                "updates": _updates(db, chosen, d),
                "timeline": timeline,
                "minutes": v["minutes"],
                "by_client": v["by_client"],
                "tickets": work.uses_tickets(db, ids),
            },
            c=None,
            today=d,
            real_today=today,
            prev_day=d - timedelta(days=1),
            next_day=d + timedelta(days=1),
            now=now,
            client=chosen,
            client_names=names,
            refresh=False,
            tz=tz,
        )


# ---- projects ---------------------------------------------------------------------------


@app.get("/projects", response_class=HTMLResponse)
def projects_page(request: Request, note: str = ""):
    """A client's projects in priority order: next step, open tickets by state, last touched."""
    with session() as db:
        chosen, names = _pick_client(request, db)
        rows = []
        # A client's own projects, then its sub-clients' (the same set its Today and Time count).
        for p in timetrack.mine(db, chosen) if chosen else []:
            tix = work.tickets(db, [p.id])
            open_ = [t for t in tix if t["state"] != "done"]
            rows.append(
                {
                    "p": p,
                    "open": open_,
                    "done": len(tix) - len(open_),
                    # The latest of a handoff and any session activity on the project.
                    "touched": max(
                        [t["touched"] for t in tix]
                        + [x for x in [timetrack.last_activity(db, p.id)] if x],
                        default=None,
                    ),
                    "decisions": len(work.unposted(db, [p.id])),
                }
            )
        rows.sort(key=lambda r: (r["p"].priority, r["p"].name))
        return _page(
            request,
            "projects.html",
            page="projects",
            rows=rows,
            client=chosen,
            client_names=names,
            clients=sorted({p.client for p in service.projects(db) if p.client}),
            note=note,
            now=datetime.now(UTC),
            tracker=tracker.get(db, chosen) if chosen and chosen != timetrack.ALL else None,
            branch_tickets=service.branch_tickets(db, chosen),
            parent=service.parent_of(db, chosen),
            subs=service.sub_clients(db, chosen),
            standup_days=sorted(service.standup_weekdays(db, chosen)),
            schedule=service.standup_schedule(db, chosen),
            weekdays=service.WEEKDAYS,
            client_projects=[p.name for p in timetrack.mine(db, chosen)] if chosen else [],
            export_start=(date.today() - timedelta(days=365)).isoformat(),
            export_end=date.today().isoformat(),
            past=[
                {
                    "name": c,
                    "projects": [
                        p.name for p in service.projects(db, include_archived=True) if p.client == c
                    ],
                }
                for c in service.archived_client_names(db)
            ],
        )


@app.post("/clients/tracker")
async def client_tracker(request: Request):
    """Where a client's time goes: any time tracker (#15)."""
    auth.actor(request)
    f = await _form(request)
    client = (f.get("client") or "").strip()
    try:
        with session() as db:
            service.client_name(db, client)  # an active client
            tracker.save(
                db,
                client,
                name=f.get("name", ""),
                where=f.get("where", ""),
                description=f.get("description", ""),
                projects=tracker.parse_mapping(f.get("projects", "")),
                round_minutes=int(f.get("round_minutes") or 0),
                round_mode=f.get("round_mode", ""),
                round_carry=bool(f.get("round_carry")),
                entry=f.get("entry") or None,
            )
        note = f"Saved where {client}'s time goes."
    except (service.WriteRefused, LookupError) as e:
        note = str(e)
    return _back_to_page(f, "/projects?" + urlencode({"client": client}), note)


@app.post("/clients/setup")
async def client_setup(request: Request):
    """A client's place (part of another, or on its own), its standup days and its reminder."""
    auth.actor(request)
    f = await _form(request)
    name = (f.get("client") or "").strip()
    try:
        with session() as db:
            if "parent" in f:
                service.set_parent(
                    db, name, (f.get("parent") or "").strip() or None, source="board"
                )
            if f.get("standup") == "default":
                service.set_standup_days(db, name, None, source="board")
            elif f.get("standup") == "set":
                days = [d for d in service.WEEKDAYS if f.get(f"day_{d}")]
                every = 2 if f.get("every") == "2" else 1
                time = (f.get("time") or "").strip() or None
                try:
                    start = date.fromisoformat(f["start"]) if f.get("start") else None
                except ValueError:
                    raise service.WriteRefused("The start date reads YYYY-MM-DD.") from None
                service.set_standup_days(
                    db, name, days, source="board", every=every, start=start, time=time
                )
            if "update_reminder" in f:
                sessions.set_reminder(db, name, f.get("update_reminder") or "", source="board")
            if "people" in f:
                service.set_people(
                    db,
                    name,
                    f.get("people") or "",
                    f.get("show_names") == "on",
                    sessions=f.get("sessions") == "on",
                    source="board",
                )
        note = "Saved."
    except service.WriteRefused as e:
        note = str(e)
    return _back_to_page(f, "/projects?" + urlencode({"client": name}), note)


@app.post("/decisions/{decision_id}/posted")
async def decision_posted(request: Request, decision_id: int):
    """The user put a decision on the tracker themselves."""
    who = auth.actor(request)
    f = await _form(request)
    try:
        with session() as db:
            work.mark_posted(db, decision_id, source=f"board:{who}"[:50])
        note = "Marked as posted."
    except service.WriteRefused as e:
        note = str(e)
    return _back_to_page(f, "/", note)


@app.post("/clients/people/confirm")
async def client_people_confirm(request: Request):
    """The user's answer to a session's suggestion for the people list."""
    auth.actor(request)
    f = await _form(request)
    name = (f.get("client") or "").strip()
    try:
        with session() as db:
            done = service.confirm_person(
                db, name, int(f.get("id") or 0), f.get("action") == "keep", source="board"
            )
        note = "Added to the people list." if done == "kept" else "Dropped."
    except (service.WriteRefused, ValueError) as e:
        note = str(e)
    return _back_to_page(f, "/?" + urlencode({"client": name}), note)


@app.post("/clients/branch-tickets")
async def client_branch_tickets(request: Request):
    """Whether a ticket in a branch name counts for this client."""
    auth.actor(request)
    f = await _form(request)
    on = f.get("on") == "1"
    try:
        with session() as db:
            name, changed = service.set_branch_tickets(
                db, (f.get("client") or "").strip(), on, source="board"
            )
        note = (
            f"Tickets from branch names are on for {name}."
            if on
            else f"Tickets from branch names are off for {name}"
            + (f"; {changed} past events are plain project time now." if changed else ".")
        )
        target = name
    except service.WriteRefused as e:
        note, target = str(e), f.get("client") or ""
    return _back_to_page(f, "/projects?" + urlencode({"client": target}), note)


@app.post("/clients/archive")
async def client_archive(request: Request):
    """Archive a client you've stopped working for (#12), or bring one back."""
    auth.actor(request)
    f = await _form(request)
    name = (f.get("client") or "").strip()
    try:
        with session() as db:
            if f.get("action") == "unarchive":
                done = service.unarchive_client(db, name, source="board")
                note = f"{done} is back."
            else:
                done = service.archive_client(db, name, source="board")
                note = (
                    f"{done} is archived: it's under Past clients below, where you can export "
                    "its records or bring it back."
                )
    except service.WriteRefused as e:
        note = str(e)
    return RedirectResponse("/projects?" + urlencode({"note": note}) + "#past", 303)


@app.post("/projects")
async def project_add(request: Request):
    """Add a project: the board's form for `ledger add`, with the same checks."""
    who = auth.actor(request)
    f = await _form(request)
    client = " ".join((f.get("client") or "").split()) or None
    try:
        priority = int(f.get("priority") or 3)
    except ValueError:
        priority = 0
    with session() as db:
        try:
            p = service.add_project(
                db,
                " ".join((f.get("name") or "").split()),
                client=client,
                dirs=[d.strip() for d in (f.get("dirs") or "").split(",") if d.strip()],
                priority=priority,
                source=f"board:{who}"[:50],
            )
            note = f"Added {p.name}."
        except service.WriteRefused as e:
            db.rollback()
            note = str(e)
    return _back("/projects", client or timetrack.NO_CLIENT, note)


@app.get("/projects/{name}", response_class=HTMLResponse)
def project_page(request: Request, name: str, note: str = ""):
    with session() as db:
        try:
            p = service.find(db, name)
        except LookupError:
            raise HTTPException(404, "No such project.") from None
        return _page(
            request,
            "project.html",
            page="projects",
            p=p,
            tickets=work.tickets(db, [p.id]),
            spent=spent.summary(db, p.name),
            history_url=settings().history_url.replace("{project}", quote(p.name))
            if settings().history_url
            else "",
            client=p.client or timetrack.NO_CLIENT,
            now=datetime.now(UTC),
            decisions=work.unposted(db, [p.id]),
            questions=work.open_questions(db, [p.id]),
            answered=work.answered_questions(db, [p.id]),
            note=note,
            history=list(
                db.scalars(
                    select(Handoff)
                    .where(Handoff.project_id == p.id)
                    .order_by(Handoff.id.desc())
                    .limit(30)
                )
            ),
        )


@app.post("/projects/{name}/settings")
async def project_settings(request: Request, name: str):
    """The owner's settings for a project: client, folders, priority, status, next step."""
    who = auth.actor(request)
    f = await _form(request)
    try:
        priority = int(f.get("priority") or 3)
    except ValueError:
        priority = 0
    fields = {
        "client": " ".join((f.get("client") or "").split()) or None,
        "dirs": [d.strip() for d in (f.get("dirs") or "").split(",") if d.strip()] or None,
        "priority": priority,
        "next_step": " ".join((f.get("next_step") or "").split()) or None,
    }
    if f.get("status"):
        fields["status"] = f["status"]
    with session() as db:
        try:
            p = service.update_project(db, name, source=f"board:{who}"[:50], **fields)
            note, target = "Saved.", p.name
        except LookupError:
            raise HTTPException(404, "No such project.") from None
        except service.WriteRefused as e:
            db.rollback()
            note, target = str(e), name
    return RedirectResponse(f"/projects/{quote(target)}?note={quote(note)}", 303)


# ---- standups and questions ---------------------------------------------------------------


@app.get("/standups", response_class=HTMLResponse)
def standups_page(request: Request):
    """Saved standup notes for one client, newest first. Read-only."""
    with session() as db:
        chosen, names = _pick_client(request, db)
        return _page(
            request,
            "standups.html",
            page="standups",
            notes=work.standups(db).get(chosen, []),
            client=chosen,
            client_names=names,
        )


@app.get("/people", response_class=HTMLResponse)
def people_page(request: Request):
    """A client's people, for when you haven't worked with someone in a while: role, name,
    handles on each service, a note, and when they last came up. Only for clients that keep a
    people list."""
    with session() as db:
        chosen, names = _pick_client(request, db)
        listed = service.people(db, chosen)
        ids = [p.id for p in timetrack.mine(db, chosen)] if chosen else []
        questions = work.open_questions(db, ids) if ids else []
        notes = work.standups(db).get(chosen, [])
        fields = ("yesterday", "today", "blockers", "details")
        rows = []
        for x in listed["people"]:
            if x["status"] != "confirmed":
                continue
            role = x["role"].lower()
            asks = [q for q in questions if role in (q.get("ask") or "").lower()]
            said = next(
                (
                    n.day
                    for n in notes
                    if role in " ".join((getattr(n, k) or "") for k in fields).lower()
                ),
                None,
            )
            rows.append({**x, "asks": asks, "last_standup": said})
        return _page(
            request,
            "people.html",
            page="people",
            people=rows,
            suggested=_waiting(chosen)["people"] if chosen else [],
            settings_on=listed,
            client=chosen,
            client_names=names,
        )


def _has_people(client) -> bool:
    if not client or client in (timetrack.ALL, timetrack.NO_CLIENT):
        return False
    with reading() as db:
        return bool(service.people(db, client)["people"])


templates.env.globals["has_people"] = _has_people


@app.post("/questions/{question_id}/done")
async def question_done(request: Request, question_id: int):
    """Tick off a standing question, with the answer in a line if given."""
    who = auth.actor(request)
    f = await _form(request)
    with session() as db:
        try:
            work.answer_question(
                db, question_id, answer=f.get("answer", ""), source=f"board:{who}"[:50]
            )
        except service.WriteRefused as e:
            db.rollback()
            return _back_to_page({"next": f.get("back")}, "/", str(e))
    back = f.get("back") or "/"
    return RedirectResponse(
        back if back.startswith("/") and not back.startswith("//") else "/", 303
    )


# ---- time -------------------------------------------------------------------------------


async def _api_body(request: Request) -> object:
    """A hook's JSON body. The hook handlers' database work (the token check too) runs in a
    worker thread, so a large batch never holds up other requests, /healthz included (#105)."""
    try:
        return await request.json()
    except ValueError:
        raise HTTPException(400, "JSON body required") from None


def _api_token(request: Request) -> None:
    if not tokens.valid(tokens.bearer(request.headers.get("authorization"))):
        raise HTTPException(401, "bearer token required")


@app.post("/api/activity")
async def api_activity(request: Request):
    """A session's prompt or finished reply, from its hook. Needs an API token."""
    await run_in_threadpool(_api_token, request)
    body = await _api_body(request)
    return await run_in_threadpool(_activity, request, body)


def _activity(request: Request, body: object) -> dict:
    if not isinstance(body, dict):
        raise HTTPException(400, "JSON object required")
    with session() as db:
        try:
            e = timetrack.record(
                db,
                dir=str(body.get("dir") or ""),
                branch=str(body.get("branch") or ""),
                session_id=str(body.get("session_id") or ""),
                event=str(body.get("event") or ""),
                tickets=body.get("tickets"),
            )
        except service.WriteRefused as ex:
            raise HTTPException(400, str(ex)) from None
        return {"recorded": e is not None, "matched": bool(e and e.project_id)}


@app.post("/api/activity/batch")
async def api_activity_batch(request: Request):
    """Events the importer read from session transcripts, with their own times."""
    await run_in_threadpool(_api_token, request)
    body = await _api_body(request)
    return await run_in_threadpool(_activity_batch, request, body)


def _activity_batch(request: Request, body: object) -> dict:
    events = body.get("events") if isinstance(body, dict) else None
    if not isinstance(events, list):
        raise HTTPException(400, "events: a list")
    with session() as db:
        try:
            return timetrack.record_batch(db, [e for e in events if isinstance(e, dict)])
        except service.WriteRefused as ex:
            raise HTTPException(400, str(ex)) from None


@app.post("/api/usage/batch")
async def api_usage_batch(request: Request):
    """Replies' token counts the importer read from session transcripts: counts and the model,
    never anything said. Needs an API token."""
    await run_in_threadpool(_api_token, request)
    body = await _api_body(request)
    return await run_in_threadpool(_usage_batch, request, body)


def _usage_batch(request: Request, body: object) -> dict:
    from .. import tokenuse

    records = body.get("records") if isinstance(body, dict) else None
    if not isinstance(records, list):
        raise HTTPException(400, "records: a list")
    with session() as db:
        try:
            return tokenuse.record_batch(db, [r for r in records if isinstance(r, dict)])
        except service.WriteRefused as ex:
            raise HTTPException(400, str(ex)) from None


@app.get("/api/time/hook.sh")
def time_hook():
    """The Claude Code hook. Holds no token and no folder mapping."""
    return PlainTextResponse(claude_code.hook_script(), media_type="text/x-shellscript")


@app.get("/api/time/import.py")
def time_import_script():
    """The Claude Code history importer, installed beside the hook."""
    return PlainTextResponse(claude_code.import_script(), media_type="text/x-python")


@app.get("/api/time/codex-hook.sh")
def time_codex_hook():
    """The Codex hook. Holds no token and no folder mapping."""
    return PlainTextResponse(codex.hook_script(), media_type="text/x-shellscript")


@app.get("/api/time/codex-import.py")
def time_codex_import_script():
    """The Codex history importer, installed beside its hook."""
    return PlainTextResponse(codex.import_script(), media_type="text/x-python")


@app.get("/time", response_class=HTMLResponse)
@app.get("/time/{day}", response_class=HTMLResponse)
def time_page(request: Request, day: str | None = None, note: str = ""):
    """One day's time for a client: blocks from activity, hand entries, totals, folders that
    matched nothing."""
    d = _day(day)
    with session() as db:
        chosen, names = _pick_client(request, db, allow_all=True)
        view = timetrack.day(db, chosen, d)
        pids = [p.id for p in view["projects"]]
        titles = work.titles(db, pids)
        # Entering the day by hand: its rows as the tracker should get them, ready to copy.
        tr = view.get("tracker") or {}
        entered = view.get("entered")
        enter = None
        if (
            chosen != timetrack.ALL
            and tr.get("name")
            and view["rows"]
            and d <= datetime.now(_tz()).date()
            and (not entered or entered["changed"])
        ):
            enter = timetrack.for_session(view, titles)
            enter["open"] = {k: n for k, n in timetrack.to_settle(view).items() if n}
            enter["tracker"]["entry"] = tr.get("entry", "hand")
        return _page(
            request,
            "time.html",
            titles=titles,
            enter=enter,
            name_to_id={p.name: p.id for p in view["projects"]},
            page="time",
            v=view,
            client=chosen,
            client_names=names,
            prev=d - timedelta(days=1),
            next=d + timedelta(days=1),
            note=note,
            # The Ticket box's example: a ticket you've worked on, else a made-up one.
            example_ticket=next((r["tracker_id"] for r in view["rows"] if r["tracker_id"]), None)
            or _recent_ticket(db, pids)
            or "ABC-42",
        )


def _recent_ticket(db, project_ids: list[int]) -> str | None:
    if not project_ids:
        return None
    return db.scalar(
        select(Handoff.tracker_id)
        .where(Handoff.project_id.in_(project_ids), Handoff.tracker_id.is_not(None))
        .order_by(Handoff.created_at.desc())
        .limit(1)
    )


@app.get("/week", response_class=HTMLResponse)
def week_page(request: Request, of: str | None = None):
    """Everything done in a week, by client and project: hours, AI usage and each ticket."""
    from .. import weekview

    d = _day(of)
    with session() as db:
        chosen, names = _pick_client(request, db, allow_all=True)
        return _page(
            request,
            "week.html",
            page="week",
            w=weekview.build(db, chosen, d),
            client=chosen,
            client_names=names,
        )


@app.get("/time-week")
def time_week_page(request: Request):
    """Where the week was before 0.4.0: bookmarks keep their week and client."""
    query = request.url.query
    return RedirectResponse("/week" + (f"?{query}" if query else ""), 307)


def _token_range(rng: str, start: str, end: str) -> tuple[date, date, str]:
    """The days the AI usage page covers: a named range, or start and end."""
    today = _day(None)
    if start or end:
        a = date.fromisoformat(start) if start else today.replace(day=1)
        b = date.fromisoformat(end) if end else today
        return a, b, "custom"
    first = today.replace(day=1)
    if rng == "week":
        return today - timedelta(days=today.weekday()), today, rng
    if rng == "last-month":
        last = first - timedelta(days=1)
        return last.replace(day=1), last, rng
    if rng == "30":
        return today - timedelta(days=29), today, rng
    if rng == "year":
        return today.replace(month=1, day=1), today, rng
    return first, today, "month"


@app.get("/tokens", response_class=HTMLResponse)
def tokens_page(request: Request, range: str = "month", start: str = "", end: str = ""):
    """What a client's sessions used, per project and model, at API prices and as a share of
    your subscription, for a range of days."""
    from .. import tokenuse

    try:
        a, b, rng = _token_range(range, start, end)
    except ValueError:
        a, b, rng = _token_range("month", "", "")
    with session() as db:
        chosen, names = _pick_client(request, db, allow_all=True)
        note = ""
        try:
            t = tokenuse.summary(db, chosen, a, b)
        except service.WriteRefused as e:
            a, b, rng = _token_range("month", "", "")
            t, note = tokenuse.summary(db, chosen, a, b), str(e)
        return _page(
            request,
            "tokens.html",
            page="usage",
            t=t,
            rng=rng,
            client=chosen,
            client_names=names,
            prices_text=tokenuse.prices_text(tokenuse.prices(db)),
            subscription_text=tokenuse.subscription_text(db),
            total_tokens=tokenuse.total_tokens,
            **({"note": note} if note else {}),
        )


@app.post("/tokens/prices")
async def tokens_prices(request: Request):
    from .. import tokenuse

    f = await _form(request)
    try:
        with session() as db:
            who = auth.actor(request)
            n = tokenuse.set_prices(db, f.get("prices", ""), source=f"board:{who}"[:50])
        note = f"Saved prices for {n} models." if n else "Back to the published prices."
    except service.WriteRefused as e:
        note = str(e)
    return _back_to_page(f, "/tokens", note)


@app.post("/tokens/subscription")
async def tokens_subscription(request: Request):
    from .. import tokenuse

    f = await _form(request)
    try:
        with session() as db:
            who = auth.actor(request)
            n = tokenuse.set_subscription(db, f.get("subscription", ""), source=f"board:{who}"[:50])
        note = "Saved." if n else "Subscription cleared."
    except service.WriteRefused as e:
        note = str(e)
    return _back_to_page(f, "/tokens", note)


@app.post("/time/{day}/entered")
async def time_entered(request: Request, day: str):
    """You entered the day into the client's tracker yourself: remember it, with a copy of the
    rows as they went in."""
    who = auth.actor(request)
    f = await _form(request)
    d = _day(day)
    client = (f.get("client") or "").strip()
    try:
        with session() as db:
            timetrack.mark_entered(
                db,
                service.time_client(db, client),
                d,
                source=f"board:{who}"[:50],
                settled=bool(f.get("as_is")),
            )
        note = "Marked as entered."
    except (service.WriteRefused, LookupError) as e:
        note = str(e)
    return RedirectResponse(f"/time/{d}?" + urlencode({"client": client, "note": note}), 303)


@app.post("/time/{day}/keep")
async def time_keep_entered(request: Request, day: str):
    """A day shown as changed since it was entered: keep it as it was entered."""
    who = auth.actor(request)
    f = await _form(request)
    d = _day(day)
    client = (f.get("client") or "").strip()
    try:
        with session() as db:
            timetrack.keep_entered(
                db, service.time_client(db, client), d, source=f"board:{who}"[:50]
            )
        note = "Kept as it was entered."
    except (service.WriteRefused, LookupError) as e:
        note = str(e)
    return RedirectResponse(f"/time/{d}?" + urlencode({"client": client, "note": note}), 303)


@app.post("/time/{day}/entries")
async def time_add(request: Request, day: str):
    """Add time by hand (a meeting), or correct a block: the entry wins over computed time
    wherever they overlap."""
    auth.actor(request)
    d = _day(day)
    f = await _form(request)
    tz = _tz()
    try:
        start = datetime.combine(
            d, datetime.strptime(f.get("start", ""), "%H:%M").time(), tzinfo=tz
        )
        end = datetime.combine(d, datetime.strptime(f.get("end", ""), "%H:%M").time(), tzinfo=tz)
    except ValueError:
        note = "Start and end are times like 09:30."
    else:
        with session() as db:
            try:
                t = timetrack.add_entry(
                    db, f.get("project", ""), start, end, f.get("tracker_id"), f.get("note")
                )
                said = timetrack.correction_note(timetrack.correction_check(db, t))
                note = f"Saved. {said}" if said else "Saved."
            except (service.WriteRefused, LookupError) as e:
                db.rollback()
                note = str(e)
    return _back(f"/time/{d.isoformat()}", f.get("client", ""), note)


@app.post("/time/entries/{entry_id}/delete")
async def time_delete(request: Request, entry_id: int):
    who = auth.actor(request)
    f = await _form(request)
    with session() as db:
        t = db.get(TimeEntry, entry_id)
        if t is None:
            raise HTTPException(404, "No such entry.")
        d = t.start.astimezone(_tz()).date()
        timetrack.remove(db, entry_id, source=f"board:{who}"[:50])
    return _back(f"/time/{d.isoformat()}", f.get("client", ""), "Removed.")


@app.post("/time/{day}/possible")
async def time_possible(request: Request, day: str):
    """Keep possible time (optionally with another ticket) or drop it."""
    auth.actor(request)
    d = _day(day)
    f = await _form(request)
    client = f.get("client") or None
    try:
        with session() as db:
            done = timetrack.settle_possible(
                db,
                client,
                d,
                f.get("id", ""),
                f.get("action") == "keep",
                f.get("tracker_id") or None,
            )
        note = "Kept." if done == "kept" else "Dropped: it won't be suggested again."
    except service.WriteRefused as e:
        note = str(e)
    return _back(f"/time/{d.isoformat()}", f.get("client", ""), note)


@app.post("/time/entries/{entry_id}/keep")
async def time_keep(request: Request, entry_id: int):
    """Keep or drop a session's proposed time."""
    auth.actor(request)
    f = await _form(request)
    with session() as db:
        t = db.get(TimeEntry, entry_id)
        d = t.start.astimezone(_tz()).date() if t else _day(None)
        try:
            timetrack.keep(db, entry_id, f.get("keep") == "yes")
            note = "Kept." if f.get("keep") == "yes" else "Dropped."
        except service.WriteRefused as e:
            note = str(e)
    return _back(f"/time/{d.isoformat()}", f.get("client", ""), note)


@app.post("/time/assign")
async def time_assign(request: Request):
    """A folder that matched no project belongs to one: its time moves with it."""
    auth.actor(request)
    f = await _form(request)
    with session() as db:
        try:
            n = timetrack.assign(db, f.get("dir", ""), f.get("project", ""))
            note = f"{f.get('dir')} now belongs to {f.get('project')} ({n} events moved)."
        except LookupError as e:
            note = str(e)
    day = f.get("day", "")
    try:
        day = date.fromisoformat(day).isoformat()
    except ValueError:
        day = _day(None).isoformat()
    return _back(f"/time/{day}", f.get("client", ""), note)


# ---- settings ---------------------------------------------------------------------------


def _settings(
    request: Request,
    *,
    note: str = "",
    new_token: str = "",
    new_name: str = "",
    tool: str = "claude-code",
    name: str = "",
    command: str = "",
):
    path = config.config_path()
    with session() as db:
        token_rows = tokens.listing(db)
    cfg = sso.get()
    rows = config.effective()
    for r in rows:  # what was set on the board shows as such
        if cfg.sources.get(r["name"]) == "board":
            r["value"], r["source"] = config.mask(r["name"], cfg.values[r["name"]]), "board"
    resp = _page(
        request,
        "settings.html",
        page="settings",
        rows=rows,
        sso_cfg=cfg,
        auth_mode=auth.mode(),
        mode_locked=auth._mode_set(),
        redirect_uri=settings().board_url.rstrip("/") + "/auth/callback",
        tested=bool(cfg.tested) and cfg.tested == cfg.fingerprint(),
        config_file=str(path) if path else None,
        version=__version__,
        tokens=token_rows,
        boot_token=tokens.bootstrap(),
        note=note,
        new_token=new_token,
        new_name=new_name,
        tools=connect.TOOLS,
        machine=_machine(request),
        tool=tool,
        name=name,
        command=command,
        board_url=settings().board_url.rstrip("/"),
        here=str(request.base_url).rstrip("/"),
        client=request.query_params.get("client") or None,
        client_names=[],
    )
    if new_token or command:
        resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, note: str = ""):
    """API tokens, then every effective setting, its value (secrets masked) and where it came
    from."""
    return _settings(request, note=note)


@app.post("/settings/tokens", response_class=HTMLResponse)
async def token_create(request: Request):
    """A named API token. The page that answers is the only place it's ever shown."""
    auth.actor(request)
    f = await _form(request)
    name = " ".join((f.get("name") or "").split())[:100] or "token"
    with session() as db:
        _, token = tokens.new(db, name)
    return _settings(request, new_token=token, new_name=name)


@app.post("/settings/tokens/{token_id}/revoke")
async def token_revoke(request: Request, token_id: int):
    auth.actor(request)
    with session() as db:
        try:
            row = tokens.revoke(db, token_id)
            note = f"Revoked {row.name}."
        except LookupError as e:
            note = str(e)
    return RedirectResponse(f"/settings?note={quote(note)}", 303)


# ---- single sign-on (Settings → Sign-in) ---------------------------------------------


@app.post("/settings/sso")
async def sso_save(request: Request):
    """Save the provider's details. Values set in the environment or ledger.toml stay as they
    are; a blank secret keeps the stored one."""
    auth.actor(request)
    f = await _form(request)
    cfg = sso.get()
    values: dict[str, str | None] = {}
    for name in sso.FIELDS:
        if cfg.locked(name) or name not in f:
            continue
        value = " ".join((f.get(name) or "").split()) if name != "oidc_client_secret" else f[name]
        if name == "oidc_client_secret" and not value:
            continue
        if name == "oidc_issuer" and value and not value.startswith(("https://", "http://")):
            return RedirectResponse(
                "/settings?" + urlencode({"note": "The issuer must be an https:// URL."}) + "#sso",
                303,
            )
        values[name] = value
    sso.save(values)
    note = "Saved. Run a test sign-in before switching single sign-on on."
    if sso.get().enabled and sso.get().tested != sso.get().fingerprint():
        sso.save({sso.ENABLED: "0"})
        note = "Saved. Single sign-on is off until a test sign-in works with these settings."
    return RedirectResponse("/settings?" + urlencode({"note": note}) + "#sso", 303)


@app.post("/settings/sso/switch")
async def sso_switch(request: Request):
    """Switch single sign-on on (only after a test sign-in with exactly these settings) or off,
    and whether password sign-in stays on beside it."""
    auth.actor(request)
    f = await _form(request)
    if auth._mode_set():
        note = "Sign-in is set by auth_mode in the environment or ledger.toml, not here."
        return RedirectResponse("/settings?" + urlencode({"note": note}) + "#sso", 303)
    cfg = sso.get()
    passwords = "1" if f.get("passwords") else "0"
    if f.get("action") == "on":
        if not cfg.complete() or cfg.tested != cfg.fingerprint():
            note = "Run a test sign-in with these settings first, so nobody gets locked out."
        else:
            sso.save({sso.ENABLED: "1", sso.PASSWORDS: passwords})
            note = "Single sign-on is on." + (
                " Password sign-in still works too." if passwords == "1" else ""
            )
    elif f.get("action") == "off":
        sso.save({sso.ENABLED: "0"})
        note = "Single sign-on is off: sign in with a password."
    else:
        sso.save({sso.PASSWORDS: passwords})
        note = "Saved."
    return RedirectResponse("/settings?" + urlencode({"note": note}) + "#sso", 303)


# ---- export -----------------------------------------------------------------------------


@app.get("/export/time.csv")
def export_time(
    request: Request, start: str = "", end: str = "", client: str = "", project: str = ""
):
    """Billed time for a range of days as CSV, as the Time page shows it; one project's (with
    its estimates, marked) with `project`."""
    from .. import export

    today = _day(None)
    try:
        a = date.fromisoformat(start) if start else today - timedelta(days=30)
        b = date.fromisoformat(end) if end else today
        with session() as db:
            text = export.time_csv(db, client or None, a, b, project or None)
    except (ValueError, LookupError, service.WriteRefused) as e:
        return PlainTextResponse(str(e), status_code=400)
    who = f"{project}-" if project else ""
    name = f"ledger-time-{who}{a.isoformat()}-to-{b.isoformat()}.csv"
    return PlainTextResponse(
        text,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@app.get("/export/tokens.csv")
def export_tokens(request: Request, start: str = "", end: str = "", client: str = ""):
    """Tokens per project and model for a range of days, at API prices and as a share of the
    subscription, as CSV."""
    from .. import export

    today = _day(None)
    try:
        a = date.fromisoformat(start) if start else today.replace(day=1)
        b = date.fromisoformat(end) if end else today
        with session() as db:
            text = export.tokens_csv(db, client or None, a, b)
    except (ValueError, service.WriteRefused) as e:
        return PlainTextResponse(str(e), status_code=400)
    name = f"ledger-tokens-{a.isoformat()}-to-{b.isoformat()}.csv"
    return PlainTextResponse(
        text,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@app.get("/export/ledger.json")
def export_all(request: Request, client: str = ""):
    """Every record as JSON (no passwords, tokens or instance secrets); one client's with
    `?client=`."""
    import json

    from .. import export

    with session() as db:
        data = export.everything(db, client=client or None)
    slug = "".join(ch if ch.isalnum() else "-" for ch in client.lower()).strip("-")
    name = f"ledger-{slug + '-' if slug else ''}{_day(None).isoformat()}.json"
    return PlainTextResponse(
        json.dumps(data, indent=1),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


# ---- connect ----------------------------------------------------------------------------


def _machine(request: Request) -> str:
    """A guess at the machine from the browser, for the token's name. Only a default."""
    ua = request.headers.get("user-agent", "")
    for marker, name in (
        ("Macintosh", "Mac"),
        ("Windows", "Windows"),
        ("CrOS", "Chromebook"),
        ("Linux", "Linux"),
    ):
        if marker in ua:
            return name
    return "this machine"


@app.get("/connect")
def connect_page():
    """Connect lives in Settings now; old links land there."""
    return RedirectResponse("/settings#connect", 303)


@app.post("/connect", response_class=HTMLResponse)
async def connect_create(request: Request):
    """A token named after the tool and machine, and the command that sets the machine up."""
    auth.actor(request)
    f = await _form(request)
    tool = f.get("tool") if f.get("tool") in connect.TOOLS else "claude-code"
    name = " ".join((f.get("name") or "").split())[:100]
    name = name or f"{connect.TOOLS[tool]} on {_machine(request)}"
    with session() as db:
        _, token = tokens.new(db, name)
    return _settings(request, tool=tool, name=name, command=connect.command(tool, token))


@app.get("/connect/claude-code.sh")
def connect_claude_code():
    """Sets up Claude Code: MCP, the time hook and importer, the token file. Holds no token."""
    return PlainTextResponse(connect.claude_code_script(), media_type="text/x-shellscript")


@app.get("/connect/codex.sh")
def connect_codex():
    """Sets up Codex: MCP, the time hook and importer, the token file. Holds no token."""
    return PlainTextResponse(connect.codex_script(), media_type="text/x-shellscript")


@app.get("/connect/{name}.md.snippet")
def connect_snippet(name: str):
    """The instructions for a project's CLAUDE.md or AGENTS.md."""
    if name not in ("CLAUDE", "AGENTS"):
        raise HTTPException(404, "Not found")
    return PlainTextResponse(connect.snippet(f"{name}.md"), media_type="text/markdown")
