"""What one session did: which session recorded what, changes on production or waiting for a
go-ahead, and the end-of-session update written from them.

A session says which one it is with its tool's own id, the same id its activity carries. When it
doesn't, Ledger fills it in only if exactly one session is in the middle of a turn on that
project: it never picks between two.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import timetrack, work
from .config import settings
from .models import ActivityEvent, Change, Decision, Handoff, Project, Question, SessionUpdate
from .rules import with_names
from .service import (
    WriteRefused,
    _hhmm,
    _meta_json,
    _set_meta_json,
    _spelled,
    check_cap,
    check_text,
    client_name,
    free_text,
    log,
    people_shown,
    projects,
    writable,
)
from .service import tracker_id as _tracker_id

KINDS = ("production", "ready")
PARTS = (
    ("done", "Done"),
    ("production", "Changed on production"),
    ("ready", "Ready but not applied"),
    ("waiting", "Waiting"),
)
REMINDER_KEY = "update_reminders"  # {client, lower-cased: "HH:MM"}
#: How long after the set hour a session is still reminded: late evenings run past midnight.
REMIND_HOURS = 8

HOW_TO_WRITE_IT = (
    "Write the update from this record and from what you know you did in this session; leave out "
    "anything neither shows. Plain text, casual, no markdown, ready to paste into a chat. A title "
    "line, then four parts, one plain sentence per line, each detailed enough to stand alone. "
    "Done: what changed and why it matters, per ticket, with the repo and PR number. Production: "
    "anything changed there and whether it affects anyone's work. Ready: prepared changes waiting "
    "on a go-ahead, and whose. Waiting: what's blocked and on what. Leave a part empty when there "
    "is nothing. People by role, never by name: Ledger adds names where the client has them on. "
    "Show it to the user, and once they approve it save it with save_session_update."
)


def clean_id(value: str | None) -> str | None:
    sid = (value or "").strip()
    if not sid:
        return None
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}", sid):
        raise WriteRefused("session must be your session's own id.")
    return sid


def resolve(db: Session, given: str | None, project_ids: list[int]) -> str | None:
    """The session a write belongs to: the one it names, else the only session in the middle of a
    turn (a prompt not yet finished) on these projects, else None."""
    sid = clean_id(given)
    if sid:
        return sid
    since = datetime.now(UTC) - timedelta(minutes=settings().max_reply_minutes)
    last: dict[str, ActivityEvent] = {}
    for e in db.scalars(
        select(ActivityEvent)
        .where(ActivityEvent.at >= since)
        .order_by(ActivityEvent.at, ActivityEvent.id)
    ):
        last[e.session_id] = e
    live = [s for s, e in last.items() if e.event == "prompt" and e.project_id in set(project_ids)]
    return live[0] if len(live) == 1 else None


# ---- changes ------------------------------------------------------------------------------


def record_change(
    db: Session,
    name: str,
    *,
    kind: str,
    text: str,
    source: str,
    tracker_id: str = "",
    affects: str = "",
    waits_on: str = "",
    session_id: str = "",
) -> Change:
    free_text("updates", "changes")
    kind = (kind or "").strip().lower()
    if kind not in KINDS:
        raise WriteRefused(
            'kind is "production" (changed there) or "ready" (prepared, not applied).'
        )
    text, affects, waits_on = (" ".join((x or "").split()) for x in (text, affects, waits_on))
    if not text:
        raise WriteRefused("Say what changed.")
    if waits_on and kind != "ready":
        raise WriteRefused('`waits_on` goes with "ready".')
    check_text("text", text, limit=settings().question_max)
    check_text("affects", affects, limit=settings().update_max)
    check_text("waits_on", waits_on, limit=80)
    tid = _tracker_id(tracker_id, required=False)
    check_cap(db, source)
    p = writable(db, name)
    c = Change(
        project=p,
        tracker_id=tid,
        kind=kind,
        text=text,
        affects=affects or None,
        waits_on=waits_on or None,
        session_id=resolve(db, session_id, [p.id]),
        source=source,
    )
    db.add(c)
    log(db, source, "change", p.name, f"{kind} {tid or ''}".strip())
    return c


def settle_change(
    db: Session, change_id: int, applied: bool, *, source: str, affects: str = ""
) -> str:
    """A "ready" change was applied (from then on a production change), or won't be (removed)."""
    c = db.get(Change, int(change_id))
    if c is None:
        raise WriteRefused(f"No change #{change_id}.")
    if c.kind != "ready" or c.applied_at is not None:
        raise WriteRefused(f"Change #{c.id} is already on production.")
    affects = " ".join((affects or "").split())
    check_text("affects", affects, limit=settings().update_max)
    check_cap(db, source)
    writable(db, c.project.name)
    log(db, source, "change " + ("applied" if applied else "dropped"), c.project.name, f"#{c.id}")
    if not applied:
        db.delete(c)
        return "dropped"
    c.applied_at = datetime.now(UTC)
    c.affects = affects or c.affects
    return "applied"


def _change(c: Change) -> dict:
    return {
        "id": c.id,
        "project": c.project.name,
        "tracker_id": c.tracker_id,
        "what": c.text,
        "affects": c.affects,
        "waits_on": c.waits_on,
        "at": c.applied_at or c.created_at,
    }


def ready(db: Session, project_ids: list[int]) -> list[dict]:
    """Prepared changes still waiting to be applied, oldest first."""
    return [
        _change(c)
        for c in db.scalars(
            select(Change)
            .where(
                Change.project_id.in_(project_ids or [0]),
                Change.kind == "ready",
                Change.applied_at.is_(None),
            )
            .order_by(Change.created_at, Change.id)
        )
    ]


def on_production(
    db: Session, project_ids: list[int], start: datetime, end: datetime | None = None
) -> list[dict]:
    """What changed on production in a span: recorded as such, or a ready change applied."""
    at = func.coalesce(Change.applied_at, Change.created_at)
    q = select(Change).where(
        Change.project_id.in_(project_ids or [0]),
        (Change.kind == "production") | Change.applied_at.is_not(None),
        at >= start,
    )
    if end is not None:
        q = q.where(at < end)
    return [_change(c) for c in db.scalars(q.order_by(at, Change.id))]


# ---- what Ledger has on one session -------------------------------------------------------


def _today() -> date:
    return datetime.now(work._tz()).date()


def facts(db: Session, given: str = "", client: str = "") -> dict:
    """Everything recorded under a session's id since its last update from an earlier day, for
    one client (or every client it worked for)."""
    name = client_name(db, client) if client else None
    scope = timetrack.mine(db, name) if name else projects(db)
    sid = resolve(db, given, [p.id for p in scope])
    if not sid:
        raise WriteRefused(
            "Say which session: pass `session`, your own session id (in Claude Code, "
            "`echo $CLAUDE_CODE_SESSION_ID`)."
        )
    by_id = {p.id: p for p in scope}
    tz = work._tz()
    before = list(
        db.scalars(
            select(SessionUpdate)
            .where(SessionUpdate.session_id == sid, SessionUpdate.day < _today())
            .order_by(SessionUpdate.day, SessionUpdate.id)
        )
    )
    # Each client's record starts after that client's own last update.
    last = {u.client: u for u in before}

    def fresh(project_id: int, at: datetime) -> bool:
        p = by_id.get(project_id)
        if p is None:
            return False
        u = last.get(name or p.client or "")
        return u is None or at > u.saved_at

    def rows(model, at="created_at"):
        found = db.scalars(
            select(model)
            .where(model.session_id == sid, model.project_id.in_(list(by_id) or [0]))
            .order_by(getattr(model, at), model.id)
        )
        return [r for r in found if fresh(r.project_id, getattr(r, at))]

    events, handoffs = rows(ActivityEvent, "at"), rows(Handoff)
    known = work.titles(db, list(by_id))
    worked: dict[tuple, dict] = {}
    for e in events:
        p = by_id[e.project_id]
        w = worked.setdefault(
            (e.dir, e.tracker_id, e.branch_label),
            {
                "repo": e.dir,
                "project": p.name,
                "tracker_id": e.tracker_id,
                "branch": e.branch_label,
                "from": e.at,
            },
        )
        w["to"] = e.at
    current = {
        (t["project_id"], t["tracker_id"]): t
        for t in work.tickets(db, sorted({h.project_id for h in handoffs}))
    }
    tickets: dict[tuple, dict] = {}
    for h in handoffs:
        k = (h.project_id, h.tracker_id)
        t = tickets.setdefault(
            k,
            {
                "tracker_id": h.tracker_id,
                "title": known.get(k),
                "project": by_id[h.project_id].name,
                "states": [],
                "now": current[k]["state"],
                "updates": [],
                "next_step": None,
            },
        )
        if not t["states"] or t["states"][-1] != h.state:
            t["states"].append(h.state)
        if h.update_line:
            t["updates"].append(h.update_line)
        t["next_step"] = h.next_line or t["next_step"]
    changed = db.scalars(
        select(Change)
        .where(Change.session_id == sid, Change.project_id.in_(list(by_id) or [0]))
        .order_by(Change.created_at, Change.id)
    ).all()
    asked, decided = rows(Question), rows(Decision)
    touched = {r.project_id for r in (*events, *handoffs, *changed, *asked, *decided)}
    clients = sorted({by_id[i].client for i in touched if by_id[i].client})
    out = {
        "session": sid,
        "clients": [name] if name else clients,
        "since": max((u.saved_at for c, u in last.items() if not name or c == name), default=None)
        or min((r.at for r in events), default=None),
        "worked_in": list(worked.values()),
        "tickets": list(tickets.values()),
        "changed_on_production": [
            _change(c)
            for c in changed
            if (c.kind == "production" or c.applied_at)
            and fresh(c.project_id, c.applied_at or c.created_at)
        ],
        "ready_not_applied": [
            _change(c) for c in changed if c.kind == "ready" and c.applied_at is None
        ],
        "waiting": [
            {k: t[k] for k in ("tracker_id", "title", "project", "now", "next_step")}
            for t in tickets.values()
            if t["now"] in ("blocked", "in review", "approved")
        ],
        "decisions": [
            {
                "tracker_id": d.tracker_id,
                "decision": d.text,
                "posted": d.posted_at is not None,
            }
            for d in decided
        ],
        "questions": [
            {
                "tracker_id": q.tracker_id,
                "question": q.text,
                "ask": q.ask,
                "answered": q.answered_at is not None,
                "answer": q.answer,
            }
            for q in asked
        ],
        "recorded_without_a_session": _unattributed(db, events, touched, by_id),
        "previous_updates": [
            {"client": u.client, "day": u.day.isoformat(), "text": paste(u)}
            for c, u in last.items()
            if not name or c == name
        ],
        "how_to_write_it": HOW_TO_WRITE_IT,
    }
    saved = db.scalars(
        select(SessionUpdate).where(
            SessionUpdate.session_id == sid, SessionUpdate.day == datetime.now(tz).date()
        )
    ).all()
    out["saved_today"] = [
        {"client": u.client, "text": paste(u)} for u in saved if not name or u.client == name
    ]
    if len(out["clients"]) > 1:
        out["one_per_client"] = (
            "This session worked for several clients: write and save one update for each, and "
            "name no client in another's."
        )
    return out


def _unattributed(db: Session, events, touched: set[int], by_id: dict) -> list[dict]:
    """Handoffs recorded on the same projects while this session was active, with no session id:
    perhaps its own, perhaps another's. The session knows which."""
    if not events:
        return []
    return [
        {
            "tracker_id": h.tracker_id,
            "project": by_id[h.project_id].name,
            "state": h.state,
            "update": h.update_line,
            "note": "No session id: use it only if it was you.",
        }
        for h in db.scalars(
            select(Handoff)
            .where(
                Handoff.project_id.in_(touched),
                Handoff.session_id.is_(None),
                Handoff.created_at >= events[0].at,
                Handoff.created_at <= events[-1].at + timedelta(hours=1),
            )
            .order_by(Handoff.created_at, Handoff.id)
        )
    ]


# ---- the update ---------------------------------------------------------------------------


def paste(u: SessionUpdate, people: dict[str, str] | None = None) -> str:
    """The update as it's pasted: the title, then each part that has something in it."""
    out = [u.title]
    for key, head in PARTS:
        text = (getattr(u, key) or "").strip()
        if text:
            out.append(f"{head}:\n{text}")
    text = "\n\n".join(out)
    return with_names(text, people) if people else text


def save(
    db: Session,
    given: str,
    client: str,
    *,
    title: str,
    done: str = "",
    production: str = "",
    ready: str = "",
    waiting: str = "",
    day: str = "",
    source: str,
) -> SessionUpdate:
    """A session's approved update for a client and day. Saving again that day replaces it."""
    free_text("standup_notes", "session updates")
    name = client_name(db, client)
    sid = resolve(db, given, [p.id for p in timetrack.mine(db, name)])
    if not sid:
        raise WriteRefused("Say which session this is: pass `session`, your own session id.")
    try:
        when = date.fromisoformat(day.strip()) if day else _today()
    except ValueError:
        raise WriteRefused("date must be YYYY-MM-DD.") from None
    if when > _today():
        raise WriteRefused("date can't be in the future.")
    title = " ".join((title or "").split())
    if not title:
        raise WriteRefused("The update needs a title line.")
    check_text("title", title, limit=120)
    parts = {"done": done, "production": production, "ready": ready, "waiting": waiting}
    parts = {k: (v or "").strip() for k, v in parts.items()}
    for k, v in parts.items():
        check_text(k, v, limit=settings().standup_part_max)
    if not any(parts.values()):
        raise WriteRefused("This update is empty.")
    check_cap(db, source)
    u = db.scalar(
        select(SessionUpdate).where(
            SessionUpdate.session_id == sid,
            SessionUpdate.client == name,
            SessionUpdate.day == when,
        )
    )
    if u is None:
        u = SessionUpdate(session_id=sid, client=name, day=when, title=title, saved_by=source)
        db.add(u)
    u.title, u.saved_by, u.saved_at = title, source, datetime.now(UTC)
    for k, v in parts.items():
        setattr(u, k, v)
    log(db, source, "session update", None, f"{name} {when}")
    return u


def updates(
    db: Session, client: str | None, start: date, end: date | None = None
) -> list[SessionUpdate]:
    """Updates saved from `start` up to `end` (that day alone by default) for a client and those
    inside it, or for every client on All."""
    names = {p.client for p in timetrack.mine(db, client) if p.client}
    return list(
        db.scalars(
            select(SessionUpdate)
            .where(
                SessionUpdate.client.in_(names or [""]),
                SessionUpdate.day >= start,
                SessionUpdate.day < (end or start + timedelta(days=1)),
            )
            .order_by(SessionUpdate.day, SessionUpdate.saved_at, SessionUpdate.id)
        )
    )


def for_people(db: Session, u: SessionUpdate) -> str:
    """The update to paste, with names next to roles where the client has that on."""
    return paste(u, people_shown(db, u.client))


# ---- the reminder -------------------------------------------------------------------------


def reminder_time(db: Session, client: str | None) -> str:
    return _meta_json(db, REMINDER_KEY).get((client or "").lower(), "")


def set_reminder(db: Session, client: str, time: str, *, source: str) -> tuple[str, str]:
    """The hour (HH:MM) past which a client's sessions are told they can offer an update; blank
    for no reminder."""
    name = _spelled(db, client)
    at = _hhmm(time) if (time or "").strip() else ""
    table = _meta_json(db, REMINDER_KEY)
    table.pop(name.lower(), None)
    if at:
        table[name.lower()] = at
    check_cap(db, source)
    _set_meta_json(db, REMINDER_KEY, table)
    log(db, source, "update reminder", None, f"{name}: {at or 'off'}")
    return name, at


def reminder(db: Session, p: Project, sid: str | None, now: datetime | None = None) -> str | None:
    """What to tell a session that's recording something past the client's set hour, unless it
    saved an update since then."""
    text = reminder_time(db, p.client)
    if not text or not sid:
        return None
    now = (now or datetime.now(UTC)).astimezone(work._tz())
    hh, mm = (int(x) for x in text.split(":"))
    at = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if at > now:
        at -= timedelta(days=1)
    if now - at > timedelta(hours=REMIND_HOURS):
        return None
    if db.scalar(
        select(SessionUpdate.id)
        .where(
            SessionUpdate.session_id == sid,
            SessionUpdate.client == p.client,
            SessionUpdate.saved_at >= at,
        )
        .limit(1)
    ):
        return None
    return (
        f"It's past {text}. If the user is wrapping up, offer an end-of-session update: "
        "session_update gives you the record to write it from."
    )
