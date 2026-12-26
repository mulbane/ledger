"""Where each ticket stands, decisions to post, questions to take in, and standups.

References only by default: a handoff is a ticket id, its state and a short next step. The
ticket's detail stays in the tracker, which Ledger never reads; coding sessions are the bridge.
Every free-text field passes `service.check_text`.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from .config import settings
from .models import Decision, Handoff, Project, Question, StandupNote, Ticket
from .rules import MERGED_INTO_PARENT, about, as_doing, first_clause, short_title
from .service import (
    WriteRefused,
    check_cap,
    check_text,
    client_name,
    find,
    free_text,
    log,
    projects,
    writable,
)
from .service import state as _state
from .service import tracker_id as _tracker_id

#: Prose a handoff may carry only when the instance allows handoff notes.
PROSE = ("done", "remaining")
#: Prose and follow-up fields a client may send that are always refused: Ledger keeps
#: references, not content.
REFUSED = ("decisions", "follow_up", "follow_up_on", "settles", "ref")
#: Open tickets that need the owner come first.
STATE_ORDER = {
    "approved": 0,
    "blocked": 1,
    "needs re-approval": 2,
    "in review": 2,
    "waiting on PR": 2,
    "in progress": 3,
    "started": 4,
    "merged into parent": 5,
    "todo": 6,
}


def _tz() -> ZoneInfo:
    return ZoneInfo(settings().timezone)


def record(
    db: Session,
    name: str,
    *,
    tracker_id: str,
    state: str,
    next_step: str = "",
    source: str,
    at: str | datetime | None = None,
    title: str = "",
    update: str = "",
    parent: str = "",
    session_id: str = "",
    waiting_on: str = "",
    since: str | datetime | None = None,
    unblocks_when: str = "",
    meanwhile: str = "",
    ask: str = "",
    **prose,
) -> Handoff:
    """A handoff: which ticket, where it stands, and the next step.

    `parent`: with state "merged into parent", the ticket whose branch this one's PR was merged
    into (a stack). When that ticket is recorded done, this one is too.

    `session_id`: the session recording it (see `sessions.resolve`).

    `at`: when the state change really happened, to backfill earlier work from the tracker. Not
    in the future, at most `backfill_days` back, and marked as a backfill.

    A blocked ticket (#73): `waiting_on` (a role, never a name: "the platform lead") and `since`
    (when it started waiting; default, when it was first recorded blocked) are always kept;
    `unblocks_when`, `meanwhile` and `ask` are prose, kept only if "blockers" is allowed."""
    unknown = sorted(set(prose) - set(PROSE) - set(REFUSED))
    if unknown:
        raise WriteRefused(f"Unknown field(s): {', '.join(unknown)}.")
    sent = sorted(k for k, v in prose.items() if v and (k in REFUSED or k in PROSE))
    if any(k in REFUSED for k in sent) or (sent and not settings().free_text("handoff_notes")):
        raise WriteRefused(
            f"This instance keeps references only: {', '.join(sent)} can't be recorded. Send "
            f"the ticket, its state and a next step of at most {settings().next_step_max} "
            "characters."
        )
    tid = _tracker_id(tracker_id)
    from .sessions import resolve

    st = _state(state)
    parent_tid = _tracker_id(parent, required=False) if parent else None
    if st == MERGED_INTO_PARENT and not parent_tid:
        raise WriteRefused('"merged into parent" needs `parent`: the ticket it was merged into.')
    if parent_tid and st != MERGED_INTO_PARENT:
        raise WriteRefused('`parent` goes with the state "merged into parent".')
    if parent_tid == tid:
        raise WriteRefused("A ticket can't be merged into itself.")
    next_step = (next_step or "").strip()
    if next_step:
        check_text("next_step", next_step, limit=settings().next_step_max)
    title = " ".join((title or "").split())
    if title:
        check_text("title", title, limit=settings().title_max)
    update = " ".join((update or "").split())
    if update:
        if not settings().free_text("updates"):
            raise WriteRefused("This instance doesn't keep updates: send the state and next step.")
        check_text("update", update, limit=settings().update_max)
    blocker = _blocker(st, waiting_on, since, unblocks_when, meanwhile, ask)
    notes = {k: (prose.get(k) or "").strip() or None for k in PROSE}
    for k, v in notes.items():
        if v:
            check_text(k, v, limit=settings().standup_part_max)
    when = backfill_time(at)
    check_cap(db, source)
    p = writable(db, name)
    sid = resolve(db, session_id, [p.id])
    if title:
        set_title(db, p, tid, title)
    h = Handoff(
        project=p,
        source=f"{source}:backfill" if when else source,
        tracker_id=tid,
        state=st,
        done=notes["done"],
        remaining=notes["remaining"],
        update_line=update or None,
        next_line=next_step or None,
        parent=parent_tid,
        session_id=sid,
        blocker=json.dumps(blocker) if blocker else None,
    )
    if when:
        h.created_at = when
    db.add(h)
    if st == "done":
        db.flush()
        _close_children(db, p, tid, source=source, at=h.created_at, sid=sid)
    if next_step and not when:  # a backfill never overwrites today's next step
        p.next_step, p.next_step_set_at = next_step, datetime.now(UTC)
    log(db, source, "handoff", p.name, f"{tid} {st}")
    return h


#: Groups of standup notes by where work stands (#73), in the order they're read out.
STANDS = (
    "merged",
    "in_review",
    "needs_reapproval",
    "waiting_on_pr",
    "blocked",
    "in_progress",
)
STAND_OF = {
    "in review": "in_review",
    "needs re-approval": "needs_reapproval",
    "waiting on PR": "waiting_on_pr",
    "blocked": "blocked",
    "in progress": "in_progress",
    "started": "in_progress",
    "approved": "in_progress",
}
STAND_TITLES = {
    "merged": "Merged",
    "in_review": "Waiting on review",
    "needs_reapproval": "Waiting on re-approval",
    "waiting_on_pr": "Waiting on another PR",
    "blocked": "Blocked",
    "in_progress": "In progress",
}


def spoken_time(t: datetime) -> str:
    """A time as read out at standup, in the board's time zone: "Tue 3:40 PM"."""
    t = t.astimezone(_tz())
    return f"{t:%a} {t.hour % 12 or 12}:{t:%M} {'AM' if t.hour < 12 else 'PM'}"


#: What a blocker may say beyond who it waits on and since when: prose, kept only if the
#: instance allows "blockers".
BLOCKER_PROSE = ("unblocks_when", "meanwhile", "ask")


def _blocker(state, waiting_on, since, unblocks_when, meanwhile, ask) -> dict:
    prose = {
        "unblocks_when": " ".join((unblocks_when or "").split()),
        "meanwhile": " ".join((meanwhile or "").split()),
        "ask": " ".join((ask or "").split()),
    }
    role = " ".join((waiting_on or "").split())
    if not (role or since or any(prose.values())):
        return {}
    if state != "blocked":
        raise WriteRefused('waiting_on, since, unblocks_when, meanwhile and ask go with "blocked".')
    out: dict = {}
    if role:
        check_text("waiting_on", role, limit=80)
        out["waiting_on"] = role
    if since:
        try:
            t = since if isinstance(since, datetime) else datetime.fromisoformat(str(since))
        except ValueError:
            raise WriteRefused("since: an ISO time, e.g. 2026-03-03T15:40-05:00.") from None
        if t.tzinfo is None:
            t = t.replace(tzinfo=_tz())
        if t > datetime.now(UTC) + timedelta(minutes=5):
            raise WriteRefused("since can't be in the future.")
        out["since"] = t.astimezone(UTC).isoformat()
    sent = [k for k, v in prose.items() if v]
    if sent and not settings().free_text("blockers"):
        raise WriteRefused(
            f"This instance keeps references only: {', '.join(sent)} can't be recorded (add "
            "'blockers' to free_text_allowed to allow it). waiting_on and since are kept."
        )
    for k in sent:
        check_text(k, prose[k], limit=settings().standup_part_max)
        out[k] = prose[k]
    return out


def blocker(db: Session, project_id: int, tracker_id: str) -> dict | None:
    """What a blocked ticket waits on, from the handoffs of its current blocked run: each field
    as last given, and since when (as given, else when it was first recorded blocked). None if
    it isn't blocked."""
    rows = db.scalars(
        select(Handoff)
        .where(Handoff.project_id == project_id, Handoff.tracker_id == tracker_id)
        .order_by(Handoff.created_at.desc(), Handoff.id.desc())
    ).all()
    run = []
    for h in rows:
        if h.state != "blocked":
            break
        run.append(h)
    if not run:
        return None
    out: dict = {"since": run[-1].created_at.astimezone(UTC).isoformat()}
    for h in reversed(run):
        out.update(json.loads(h.blocker) if h.blocker else {})
    out["since"] = datetime.fromisoformat(out["since"])
    return out


def _close_children(
    db: Session, p: Project, parent_tid: str, *, source: str, at, sid: str | None = None
) -> None:
    """The parent landed: every ticket of the client still "merged into parent" with it is done
    too (and theirs in turn)."""
    from .service import projects as _projects

    client = (p.client or "").lower()
    ids = [x.id for x in _projects(db, include_archived=True) if (x.client or "").lower() == client]
    for t in tickets(db, ids):
        if t["state"] == MERGED_INTO_PARENT and t.get("parent") == parent_tid:
            child = db.get(Project, t["project_id"])
            db.add(
                Handoff(
                    project=child,
                    source=f"{source}:parent",
                    tracker_id=t["tracker_id"],
                    state="done",
                    update_line=f"Landed with {parent_tid}.",
                    created_at=at,
                    session_id=sid,
                )
            )
            log(db, source, "handoff", child.name, f"{t['tracker_id']} done with {parent_tid}")
            db.flush()
            _close_children(db, child, t["tracker_id"], source=source, at=at, sid=sid)


def backfill_time(at) -> datetime | None:
    """`at` as an aware time: an ISO time, or a date (noon that day in the instance timezone)."""
    if at in (None, ""):
        return None
    tz = _tz()
    if isinstance(at, str):
        text = at.strip()
        try:
            when = datetime.fromisoformat(text)
        except ValueError:
            raise WriteRefused("at must be a date (YYYY-MM-DD) or an ISO time.") from None
        if len(text) == 10:  # a bare date: noon that day, or now if that's still ahead
            when = min(when.replace(hour=12, tzinfo=tz), datetime.now(tz))
    else:
        when = at
    if when.tzinfo is None:
        when = when.replace(tzinfo=tz)
    now = datetime.now(UTC)
    days = settings().backfill_days
    if when > now + timedelta(minutes=5):
        raise WriteRefused("at can't be in the future.")
    if when < now - timedelta(days=days):
        raise WriteRefused(f"at can be at most {days} days back.")
    return when


def open_items(db: Session, p: Project) -> list[dict]:
    """Each ticket's latest state, for tickets not done, most urgent first."""
    latest: dict[str, Handoff] = {}
    for h in db.scalars(
        select(Handoff).where(Handoff.project_id == p.id).order_by(Handoff.created_at, Handoff.id)
    ):
        latest[h.tracker_id] = h
    items = [
        {"tracker_id": t, "state": h.state, "last_touched": h.created_at}
        for t, h in latest.items()
        if h.state != "done"
    ]
    return sorted(
        items, key=lambda i: (STATE_ORDER.get(i["state"], 9), -i["last_touched"].timestamp())
    )


def brief(db: Session, name: str) -> dict:
    from .sessions import ready

    p = find(db, name)
    s = settings()
    return {
        "project": p.name,
        "client": p.client,
        "priority": p.priority,
        "status": p.status,
        "next_step": p.next_step,
        "rules": p.rules,
        "open_items": open_items(db, p),
        "unposted_decisions": unposted(db, [p.id]),
        "ready_not_applied": ready(db, [p.id]),
        "open_questions": open_questions(db, [p.id]),
        "recent_answers": answered_questions(db, [p.id], limit=5),
        "how_to_hand_off": (
            "record_handoff with the ticket (tracker_id), its state ("
            + ", ".join(s.task_states)
            + f") and a next step of at most {s.next_step_max} characters. Nothing else: the "
            "ticket's detail stays in the tracker."
        ),
    }


def whats_next(db: Session, limit: int = 3) -> list[dict]:
    out = []
    for p in projects(db):
        if p.status != "active":
            continue
        items = open_items(db, p)
        out.append(
            {
                "project": p.name,
                "client": p.client,
                "priority": p.priority,
                "next_step": p.next_step,
                "first": items[0] if items else None,
            }
        )
    out.sort(key=lambda o: (o["priority"], STATE_ORDER.get((o["first"] or {}).get("state"), 9)))
    return out[:limit]


def list_projects(db: Session) -> list[dict]:
    return [
        {
            "project": p.name,
            "client": p.client,
            "status": p.status,
            "priority": p.priority,
            "open_items": len(open_items(db, p)),
        }
        for p in projects(db)
    ]


# ---- standups -----------------------------------------------------------------------------


def _client_projects(db: Session, client: str) -> list[Project]:
    mine = [p for p in projects(db) if (p.client or "").lower() == client.strip().lower()]
    if not mine:
        raise LookupError(f"No projects for client {client!r}.")
    return mine


def latest_lines(db: Session, project_ids: list[int], before: datetime | None = None) -> dict:
    """Each ticket's latest update and next step from its handoffs: (project_id, ticket) ->
    {"update", "update_at", "next"}."""
    q = select(Handoff).where(Handoff.project_id.in_(project_ids or [0]))
    if before is not None:
        q = q.where(Handoff.created_at < before)
    out: dict[tuple, dict] = {}
    for h in db.scalars(q.order_by(Handoff.created_at, Handoff.id)):
        e = out.setdefault(
            (h.project_id, h.tracker_id), {"update": None, "update_at": None, "next": None}
        )
        if h.update_line:
            e["update"], e["update_at"] = h.update_line, h.created_at
        if h.next_line:
            e["next"] = h.next_line
    return out


def standup(db: Session, client: str, today: date | None = None) -> dict:
    """The facts for a client's standup: the last working day before today (the latest day with
    handoffs, so Monday covers Friday), what moved that day, what's in progress and what's
    blocked. References only: the session expands them with the tracker's titles."""
    tz = _tz()
    today = today or datetime.now(tz).date()
    mine = _client_projects(db, client)
    ids = [p.id for p in mine]
    start = datetime.combine(today, datetime.min.time(), tzinfo=tz)
    rows = list(
        db.scalars(
            select(Handoff)
            .where(Handoff.project_id.in_(ids), Handoff.created_at < start)
            .order_by(Handoff.created_at, Handoff.id)
        )
    )
    prev = _notes(last_notes(db, mine[0].client, before=today))
    if not rows:
        return {
            "client": mine[0].client,
            "day": None,
            "previous_notes": prev,
            "unposted_decisions": unposted(db, ids),
            "open_questions": open_questions(db, ids),
            "wins_this_week": [],
            "moved": [],
            "now": [],
            "blocked": [],
            "where_things_stand": {k: [] for k in STANDS},
            "next_steps": {p.name: p.next_step for p in mine if p.next_step},
        }
    names = {p.id: p.name for p in mine}

    def moves_on(day: date, until: date | None = None) -> list[dict]:
        """What really moved from `day` up to `until` (the next day by default): a ticket whose
        state at the end differs from the start (re-recording the same state isn't a move)."""
        start = datetime.combine(day, datetime.min.time(), tzinfo=tz)
        end = datetime.combine(until or day + timedelta(days=1), datetime.min.time(), tzinfo=tz)
        before: dict[tuple, str] = {}
        moved: dict[tuple, dict] = {}
        for h in rows:
            k = (h.project_id, h.tracker_id)
            if h.created_at < start:
                before[k] = h.state
            elif h.created_at < end:
                m = moved.setdefault(
                    k,
                    {
                        "tracker_id": h.tracker_id,
                        "project": names[h.project_id],
                        "from": before.get(k),
                        "states": [],
                    },
                )
                if not m["states"] or m["states"][-1] != h.state:
                    m["states"].append(h.state)
                if h.update_line:
                    m["update"] = h.update_line
        return [
            {**m, "to": m["states"][-1]}
            for m in moved.values()
            if m["states"][-1] != m["from"] and set(m["states"]) != {"todo"}
        ]

    # What a standup covers: for a daily one, the latest day before today when something really
    # changed; for a weekly or fortnightly one, everything since the last meeting.
    last = None if daily(db, mine[0].client or "") else previous_standup(db, mine[0].client, today)
    if last:
        day, until, real = last, today, moves_on(last, today)
    else:
        days = sorted({h.created_at.astimezone(tz).date() for h in rows}, reverse=True)
        day, until, real = days[0], days[0] + timedelta(days=1), []
        for candidate in days:
            found = moves_on(candidate)
            if found:
                day, until, real = candidate, candidate + timedelta(days=1), found
                break
    from . import sessions

    lines = latest_lines(db, ids)
    span = [datetime.combine(d, datetime.min.time(), tzinfo=tz) for d in (day, until)]
    now, blocked = [], []
    for p in mine:
        for i in open_items(db, p):
            line = lines.get((p.id, i["tracker_id"]), {})
            entry = {
                "tracker_id": i["tracker_id"],
                "project": p.name,
                "state": i["state"],
                "update": line.get("update"),
                "next": line.get("next"),
            }
            if i["state"] == "blocked":
                b = blocker(db, p.id, i["tracker_id"]) or {}
                if b.get("since"):
                    b["since"] = spoken_time(b["since"])
                entry["blocker"] = b
            (blocked if i["state"] == "blocked" else now).append(entry)
    # Where work stands, for notes grouped by status (#73): what merged over the span, what
    # waits on a first review, on re-approval, on another PR, what's blocked, what's under way.
    stands: dict[str, list] = {k: [] for k in STANDS}
    for m in real:
        if m["to"] in ("done", MERGED_INTO_PARENT):
            line = lines.get((next(p.id for p in mine if p.name == m["project"]), m["tracker_id"]))
            stands["merged"].append(
                {
                    "tracker_id": m["tracker_id"],
                    "project": m["project"],
                    "update": m.get("update") or (line or {}).get("update"),
                }
            )
    for e in now + blocked:
        group = STAND_OF.get(e["state"])
        if group:
            stands[group].append({k: v for k, v in e.items() if k != "state"})
    return {
        "client": mine[0].client,
        "day": day.isoformat(),
        "until": until.isoformat(),  # the covered span ends before this day
        "previous_notes": prev,
        "unposted_decisions": unposted(db, ids),
        "open_questions": open_questions(db, ids),
        "wins_this_week": wins(db, ids),
        # Real moves only: not a ticket only put on the list ("todo"), nor one re-recorded in
        # the state it was already in.
        "moved": real,
        # What sessions said they did over the span, and what they changed on production.
        "session_updates": [
            {"day": u.day.isoformat(), "text": sessions.paste(u)}
            for u in sessions.updates(db, mine[0].client, day, until)
        ],
        "changed_on_production": sessions.on_production(db, ids, *span),
        "ready_not_applied": sessions.ready(db, ids),
        "now": now,
        "blocked": blocked,
        "where_things_stand": stands,
        "next_steps": {p.name: p.next_step for p in mine if p.next_step},
        "how_to_write_it": (
            "Start Yesterday from previous_notes' Today, and build on session_updates, which the "
            "user approved. Look up each ticket's title and what "
            "changed in the tracker with your own tools, and write Yesterday / Today / Blockers, "
            "plus Wins (the positives to lead with, from wins_this_week) and Details (short facts "
            "to answer likely questions). In Details, group work by where_things_stand (Merged, "
            "Waiting on review, Waiting on re-approval, Waiting on another PR, Blocked, In "
            "progress), each item its title, ticket and one sentence on what it does for people, "
            "not how it's built. In Blockers, give each blocked ticket in full: what's blocked "
            "and why, who it waits on (a role) and since when, what unblocks it, what's happening "
            "meanwhile, and the ask, from its blocker. Show it to the user; once they approve it, "
            "save it with save_standup."
        ),
    }


def last_notes(db: Session, client: str, *, before: date) -> StandupNote | None:
    return db.scalars(
        select(StandupNote)
        .where(StandupNote.client == client, StandupNote.day < before)
        .order_by(StandupNote.day.desc())
        .limit(1)
    ).first()


def _notes(n: StandupNote | None) -> dict | None:
    if n is None:
        return None
    return {
        "day": n.day.isoformat(),
        "yesterday": n.yesterday,
        "today": n.today,
        "blockers": n.blockers,
        "wins": n.wins,
        "details": n.details,
    }


def save_standup(
    db: Session,
    client: str,
    day,
    *,
    yesterday: str,
    today: str,
    blockers: str,
    source: str,
    wins: str = "",
    details: str = "",
) -> StandupNote:
    """Approved standup notes for a day. Saving again that day replaces them."""
    free_text("standup_notes", "standup notes")
    if isinstance(day, str):
        try:
            day = date.fromisoformat(day.strip())
        except ValueError:
            raise WriteRefused("date must be YYYY-MM-DD.") from None
    parts = (
        ("yesterday", yesterday),
        ("today", today),
        ("blockers", blockers),
        ("wins", wins),
        ("details", details),
    )
    for field, text in parts:
        check_text(field, text or "", limit=settings().standup_part_max)
    if not any((text or "").strip() for _, text in parts):
        raise WriteRefused("These notes are empty.")
    check_cap(db, source)
    name = client_name(db, client)
    n = db.scalar(select(StandupNote).where(StandupNote.client == name, StandupNote.day == day))
    if n is None:
        n = StandupNote(client=name, day=day, saved_by=source)
        db.add(n)
    n.yesterday, n.today, n.blockers = (
        (yesterday or "").strip(),
        (today or "").strip(),
        (blockers or "").strip(),
    )
    n.wins, n.details = (wins or "").strip(), (details or "").strip()
    n.saved_by, n.saved_at = source, datetime.now(UTC)
    log(db, source, "standup", None, f"{name} {day}")
    return n


def standups(db: Session) -> dict[str, list[StandupNote]]:
    out: dict[str, list[StandupNote]] = {}
    for n in db.scalars(select(StandupNote).order_by(StandupNote.day.desc(), StandupNote.client)):
        out.setdefault(n.client, []).append(n)
    return out


# ---- decisions ----------------------------------------------------------------------------


def record_decision(
    db: Session, name: str, *, tracker_id: str, text: str, source: str, session_id: str = ""
) -> Decision:
    """A decision that has to reach the tracker: kept until marked posted."""
    from .sessions import resolve

    free_text("decisions", "decisions")
    tid = _tracker_id(tracker_id)
    text = " ".join((text or "").split())
    if not text:
        raise WriteRefused("The decision is empty.")
    check_text("text", text, limit=settings().decision_max)
    check_cap(db, source)
    p = writable(db, name)
    sid = resolve(db, session_id, [p.id])
    d = Decision(project=p, tracker_id=tid, text=text, source=source, session_id=sid)
    db.add(d)
    log(db, source, "decision", p.name, tid)
    return d


def mark_posted(db: Session, decision_id: int, *, source: str) -> Decision:
    d = db.get(Decision, int(decision_id))
    if d is None:
        raise WriteRefused(f"No decision #{decision_id}.")
    if d.posted_at is not None:
        raise WriteRefused(f"Decision #{d.id} was already marked posted.")
    check_cap(db, source)
    d.posted_at, d.posted_by = datetime.now(UTC), source
    log(db, source, "posted", d.project.name, f"decision {d.id}")
    return d


def drop_decision(db: Session, decision_id: int, *, reason: str, source: str) -> None:
    """A decision recorded by mistake (a duplicate, or one reversed): removed, with the reason in
    the write log. Marking it posted would claim a post that never happened."""
    d = db.get(Decision, int(decision_id))
    if d is None:
        raise WriteRefused(f"No decision #{decision_id}.")
    if d.posted_at is not None:
        raise WriteRefused(f"Decision #{d.id} is already posted; it stays on the record.")
    reason = " ".join((reason or "").split())
    if not reason:
        raise WriteRefused("Say why it's being dropped.")
    check_text("reason", reason, limit=140)
    check_cap(db, source)
    log(db, source, "drop decision", d.project.name, f"#{d.id} {d.tracker_id}: {reason}")
    db.delete(d)


def unposted(db: Session, project_ids: list[int]) -> list[dict]:
    """Decisions not yet on the tracker, oldest first."""
    return [
        {
            "id": d.id,
            "project": d.project.name,
            "tracker_id": d.tracker_id,
            "decision": d.text,
            "decided": d.created_at,
        }
        for d in db.scalars(
            select(Decision)
            .where(Decision.project_id.in_(project_ids or [0]), Decision.posted_at.is_(None))
            .order_by(Decision.created_at, Decision.id)
        )
    ]


# ---- tickets and titles -------------------------------------------------------------------


def tickets(db: Session, project_ids: list[int]) -> list[dict]:
    """Every ticket's current state, since when, and its history of states. Most urgent first,
    then the longest in its state. The same id in two projects is two rows."""
    by: dict[tuple[int, str], dict] = {}
    names = {p.id: p.name for p in projects(db)}
    for h in db.scalars(
        select(Handoff)
        .where(Handoff.project_id.in_(project_ids or [0]))
        .order_by(Handoff.created_at, Handoff.id)
    ):
        t = by.setdefault(
            (h.project_id, h.tracker_id),
            {
                "tracker_id": h.tracker_id,
                "project": names.get(h.project_id),
                "project_id": h.project_id,
                "history": [],
            },
        )
        if not t["history"] or t["history"][-1]["state"] != h.state:
            t["history"].append({"state": h.state, "at": h.created_at})
        t["touched"] = h.created_at
        t["parent"] = h.parent
    known = titles(db, project_ids)
    for t in by.values():
        t["state"] = t["history"][-1]["state"]
        t["since"] = t["history"][-1]["at"]
        t["title"] = known.get((t["project_id"], t["tracker_id"]))
    order = {**STATE_ORDER, "done": 9}
    return sorted(by.values(), key=lambda t: (order.get(t["state"], 8), t["since"]))


def wins(db: Session, project_ids: list[int], *, days: int = 7, now=None) -> list[dict]:
    """Tickets that reached done or in review in the last `days`: the positives to lead with.
    One row per ticket, at the furthest it got."""
    cutoff_at = (now or datetime.now(UTC)) - timedelta(days=days)
    best: dict[tuple, dict] = {}
    for t in tickets(db, project_ids):
        for step in t["history"]:
            if step["state"] in ("done", "in review") and step["at"] >= cutoff_at:
                w = {
                    "tracker_id": t["tracker_id"],
                    "project": t["project"],
                    "state": step["state"],
                    "at": step["at"],
                }
                k = (w["project"], w["tracker_id"])
                cur = best.get(k)
                if cur is None or (w["state"] == "done", w["at"]) > (
                    cur["state"] == "done",
                    cur["at"],
                ):
                    best[k] = w
    return sorted(best.values(), key=lambda w: w["at"], reverse=True)


def set_title(db: Session, p: Project, tracker_id: str, title: str) -> None:
    t = db.scalar(select(Ticket).where(Ticket.project_id == p.id, Ticket.tracker_id == tracker_id))
    if t is None:
        db.add(Ticket(project_id=p.id, tracker_id=tracker_id, title=title))
    else:
        t.title = title


def titles(db: Session, project_ids: list[int]) -> dict[tuple[int, str], str]:
    return {
        (t.project_id, t.tracker_id): t.title
        for t in db.scalars(select(Ticket).where(Ticket.project_id.in_(project_ids or [0])))
    }


# ---- questions ----------------------------------------------------------------------------


def record_question(
    db: Session,
    name: str,
    *,
    text: str,
    source: str,
    tracker_id: str = "",
    ask: str = "",
    session_id: str = "",
) -> Question:
    """A question to take into conversations, until it's ticked off."""
    from .sessions import resolve

    free_text("questions", "questions")
    text = " ".join((text or "").split())
    if not text:
        raise WriteRefused("The question is empty.")
    check_text("question", text, limit=settings().question_max)
    ask = " ".join((ask or "").split())
    if ask:
        check_text("ask", ask, limit=80)
    tid = _tracker_id(tracker_id, required=False)
    check_cap(db, source)
    p = writable(db, name)
    q = Question(
        project=p,
        tracker_id=tid,
        text=text,
        ask=ask or None,
        source=source,
        session_id=resolve(db, session_id, [p.id]),
    )
    db.add(q)
    log(db, source, "question", p.name, tid or "")
    return q


def answer_question(db: Session, question_id: int, *, answer: str = "", source: str) -> Question:
    q = db.get(Question, int(question_id))
    if q is None:
        raise WriteRefused(f"No question #{question_id}.")
    if q.answered_at is not None:
        raise WriteRefused(f"Question #{q.id} is already ticked off.")
    answer = " ".join((answer or "").split())
    if answer:
        check_text("answer", answer, limit=settings().question_max)
    check_cap(db, source)
    q.answered_at, q.answer, q.answered_by = datetime.now(UTC), answer or None, source
    log(db, source, "answered", q.project.name, f"question {q.id}")
    return q


def open_questions(db: Session, project_ids: list[int]) -> list[dict]:
    return [
        {
            "id": q.id,
            "project": q.project.name,
            "tracker_id": q.tracker_id,
            "question": q.text,
            "ask": q.ask,
            "asked": q.created_at,
        }
        for q in db.scalars(
            select(Question)
            .where(Question.project_id.in_(project_ids or [0]), Question.answered_at.is_(None))
            .order_by(Question.created_at, Question.id)
        )
    ]


def answered_questions(db: Session, project_ids: list[int], limit: int = 20) -> list[dict]:
    """Questions ticked off, newest first, with the answer if one was given."""
    return [
        {
            "id": q.id,
            "project": q.project.name,
            "tracker_id": q.tracker_id,
            "question": q.text,
            "answer": q.answer,
            "answered": q.answered_at,
        }
        for q in db.scalars(
            select(Question)
            .where(Question.project_id.in_(project_ids or [0]), Question.answered_at.is_not(None))
            .order_by(Question.answered_at.desc(), Question.id.desc())
            .limit(limit)
        )
    ]


# ---- the spoken draft ---------------------------------------------------------------------

#: How a move is said out loud.
SPOKEN = {
    "done": "done",
    "in review": "sent to review",
    "approved": "approved",
    "merged into parent": "merged into the parent's branch",
    "in progress": "in progress",
    "started": "started",
    "blocked": "blocked",
    "needs re-approval": "back for re-approval",
    "waiting on PR": "waiting on another PR",
    "todo": "back on the to-do list",
}


def say(t: dict, titles_by: dict, said: set | None = None) -> str:
    """A ticket as it's spoken: "ABC-42, Migrate billing to the new API" the first time, just
    "ABC-42" after that, so the standup stays short."""
    tid = t["tracker_id"]
    key = (t.get("project"), tid)  # ticket ids are only unique per project
    if said is not None and key in said:
        return tid
    title = short_title(t.get("title") or titles_by.get(key), settings().title_words)
    if said is not None:
        said.add(key)
    return f"{tid}, {title}" if title else tid


def draft(db: Session, client: str, today: date | None = None) -> dict:
    """The standup for `today`, written from what Ledger holds. Plain code, no model: a fallback
    for days no session wrote the notes.

    The spoken part says what the day was about overall, from where the time went: **Yesterday**
    leads with what took most of it and what came of it, then what else moved; **Today** the
    main thing next; **Blockers** what waits on someone. **Notes for questions** (`details`),
    not spoken, has one line per ticket (where it stands, the time on it, the last update, what's
    next) and the time split, for when someone asks."""
    from . import timetrack

    s = settings()
    tz = _tz()
    today = today or datetime.now(tz).date()
    facts = standup(db, client, today)
    name = client_name(db, client)
    mine = [p for p in projects(db) if p.client == name]
    ids = [p.id for p in mine]
    pid = {p.name: p.id for p in mine}
    tix = tickets(db, ids)
    by = {(t["project"], t["tracker_id"]): t for t in tix}
    lines = latest_lines(db, ids)

    def info(project: str, tid: str) -> dict:
        return lines.get((pid.get(project), tid), {})

    def title(project: str, tid: str | None) -> str:
        t = by.get((project, tid)) or {}
        return short_title(t.get("title"), s.title_words) or tid or "work without a ticket"

    def sentence(text: str | None) -> str:
        t = first_clause(text or "").strip().rstrip(".")
        end = "" if t.endswith(("?", "!")) else "."
        return (t[:1].upper() + t[1:] + end) if t else ""

    def lower(text: str) -> str:
        return text[:1].lower() + text[1:] if text[:2] != text[:2].upper() else text

    # Where the time went over the day(s) covered.
    spent: dict = {}
    if facts["day"]:
        d = date.fromisoformat(facts["day"])
        end = date.fromisoformat(facts.get("until") or (d + timedelta(days=1)).isoformat())
        while d < end:
            for k, m in timetrack.day(db, name, d)["totals"]:
                spent[k] = spent.get(k, 0) + m
            d += timedelta(days=1)
    ranked = sorted(((k, m) for k, m in spent.items() if m > 0), key=lambda kv: -kv[1])
    moved = {(m["project"], m["tracker_id"]): m for m in facts["moved"]}
    covered = date.fromisoformat(facts["day"]) if facts["day"] else None
    when = (
        "yesterday"
        if covered == today - timedelta(days=1)
        else (f"{covered:%A}" if covered else "yesterday")
    )

    yesterday: list[str] = []
    top = next(((k, m) for k, m in ranked if k[1]), None)
    lead_key = None
    if top:
        lead_key = top[0]
        what = sentence(info(*lead_key).get("update"))
        yesterday.append(
            f"**Most of {when} went to {as_doing(title(*lead_key))}.**"
            + (f" {what}" if what else "")
        )
    elif facts["moved"]:
        # No time recorded: lead with what changed most (done or sent to review first).
        m = sorted(facts["moved"], key=lambda m: m["to"] not in ("done", "in review"))[0]
        lead_key = (m["project"], m["tracker_id"])
        what = sentence(m.get("update") or info(*lead_key).get("update"))
        yesterday.append(
            f"**{title(*lead_key)}: {SPOKEN.get(m['to'], m['to'])}.**"
            + (f" {what}" if what else "")
        )
    blocked = {(t["project"], t["tracker_id"]) for t in tix if t["state"] == "blocked"}
    others = [k for k, _ in ranked if k[1] and k != lead_key and k not in blocked]
    done = [
        k
        for k, m in moved.items()
        if m["to"] in ("done", "in review") and k != lead_key and k not in others
    ]
    also = []
    for k in [*others, *done][: s.standup_yesterday]:
        state = moved.get(k, {}).get("to")
        also.append(
            as_doing(title(*k))
            + (f" ({SPOKEN.get(state, state)})" if state in ("done", "in review") else "")
        )
    if also:
        yesterday.append(
            "I also worked on "
            + ", ".join(also[:-1])
            + (" and " if len(also) > 1 else "")
            + also[-1]
            + "."
        )
    if not yesterday and facts.get("previous_notes"):
        yesterday = [facts["previous_notes"]["today"]]

    plan = [t for t in tix if t["state"] == "approved"][:1]
    plan += sorted(
        (t for t in tix if t["state"] in ("in progress", "started")),
        key=lambda t: t["touched"],
        reverse=True,
    )[:1]
    plan += [t for t in tix if t["state"] == "in review"][:1]
    plan += [t for t in tix if t["state"] == "todo"][:1]
    today_line = []
    if plan:
        t = plan[0]
        nxt = info(t["project"], t["tracker_id"]).get("next")
        canned = {
            "approved": "merge it",
            "in review": "follow up on the review",
            "todo": "start it",
        }.get(t["state"], "keep going")
        today_line.append(
            f"**{title(t['project'], t['tracker_id'])}: {lower(sentence(nxt or canned))}**"
        )
        if len(plan) > 1:
            today_line.append(f"Then {lower(title(plan[1]['project'], plan[1]['tracker_id']))}.")

    # Why each blocked ticket is blocked: the update given when it became blocked (later
    # updates while it stays blocked are often about something else), else the latest one
    # recorded while blocked.
    blocked_why: dict = {}
    for t in tix:
        if t["state"] != "blocked":
            continue
        k = (t["project"], t["tracker_id"])
        rows = db.scalars(
            select(Handoff)
            .where(
                Handoff.project_id == pid.get(t["project"]), Handoff.tracker_id == t["tracker_id"]
            )
            .order_by(Handoff.created_at.desc(), Handoff.id.desc())
        ).all()
        run = []
        for h in rows:
            if h.state != "blocked":
                break
            run.append(h)
        said = [h.update_line for h in reversed(run) if h.update_line]
        if said:
            blocked_why[k] = said[0]
    blockers = []
    for t in tix:
        if t["state"] == "blocked":
            k = (t["project"], t["tracker_id"])
            why = sentence(blocked_why.get(k))
            if not why:
                nxt = info(*k).get("next")
                why = f"Blocked; next: {lower(sentence(nxt))}" if nxt else "Blocked."
            b = blocker(db, pid[t["project"]], t["tracker_id"]) or {}
            said = [why]
            if b.get("waiting_on"):
                waiting = f"Waiting on {b['waiting_on']} since {spoken_time(b['since'])}"
                if why.lower().startswith("waiting on "):
                    # The note already says what it waits for: say "waiting on" once (#97).
                    said = [f"{waiting}: {why[len('waiting on ') :]}"]
                elif why == "Blocked.":
                    said = [f"{waiting}."]  # the heading already says it's blocked
                else:
                    said.append(f"{waiting}.")
            elif b.get("since"):
                if said == ["Blocked."]:
                    said = []
                said.append(f"Blocked since {spoken_time(b['since'])}.")
            if b.get("unblocks_when"):
                said.append(f"Unblocks when {lower(sentence(b['unblocks_when']))}")
            if b.get("meanwhile"):
                said.append(f"Meanwhile {lower(sentence(b['meanwhile']))}")
            if b.get("ask"):
                said.append(f"Ask: {sentence(b['ask'])}")
            name = title(*k)
            name = name if name == k[1] else f"{name} ({k[1]})"
            blockers.append(f"**Blocked: {name}.** " + " ".join(said))

    # Notes for questions, grouped by where work stands (#73): each ticket once, under its group,
    # then the time split and what's open.
    notes = []
    group_of = {}
    for g, items in facts.get("where_things_stand", {}).items():
        for it in items:
            group_of.setdefault((it["project"], it["tracker_id"]), g)
    grouped: dict[str, list] = {g: [] for g in STANDS}
    rest: list = []
    seen = set()
    order = (
        [k for k, _ in ranked if k[1]]
        + list(moved)
        + [
            (t["project"], t["tracker_id"])
            for t in tix
            if t["state"] in ("blocked", "in review", "approved", "in progress")
        ]
    )
    for k in order:
        if k in seen or k not in by:
            continue
        seen.add(k)
        t, li = by[k], info(*k)

        def clause(text: str) -> str:
            return first_clause(text).strip().rstrip(".;:")

        def cap(text: str) -> str:
            return text[:1].upper() + text[1:]

        head = [t["state"]]
        if spent.get(k):
            head.append(about(spent[k]))
        if t.get("parent"):
            head.append(f"merged into {t['parent']}")
        said = []
        if t["state"] == "blocked" and blocked_why.get(k):
            # The line already says "blocked": the note says on what (#97).
            said.append(cap(clause(blocked_why[k])) + ".")
        elif li.get("update"):
            said.append(cap(clause(li["update"])) + ".")
        if li.get("next"):
            said.append(f"Next: {lower(clause(li['next']))}.")
        line = " ".join([f"{k[1]} {title(*k)}: {', '.join(head)}.", *said])
        (grouped[group_of[k]] if k in group_of else rest).append(line)
    for g in STANDS:
        if grouped[g]:
            notes.append(f"{STAND_TITLES[g]}:")
            notes += [f"- {x}" for x in grouped[g]]
    if rest and any(grouped.values()):
        notes.append("Also:")
        notes += [f"- {x}" for x in rest]
    else:
        notes += rest
    if ranked:
        total = sum(m for _, m in ranked)
        split = ", ".join(f"{title(*k) if k[1] else k[0]} {about(m)}" for k, m in ranked[:4])
        notes.append(f"Time: {about(total)} in all: {split}.")
    for x in facts.get("unposted_decisions", []):
        notes.append(f"Not posted yet: {x.get('tracker_id') or ''} {x.get('decision')}".strip())
    for q in facts.get("open_questions", []):
        notes.append(f"Open question for {q.get('ask') or 'someone'}: {q.get('question')}")

    return {
        "day": today.isoformat(),
        "covers": facts["day"],
        "since": _since(facts),
        "wins": "",
        "yesterday": " ".join(yesterday),
        "today": " ".join(today_line),
        "blockers": "\n".join(blockers) or "None.",
        "details": "\n".join(notes),
    }


def cutoff(today: date, db: Session | None = None, client: str | None = None) -> datetime:
    """When the day's standup starts: the client's meeting time, else `standup_cutoff`."""
    text = settings().standup_cutoff
    if db is not None and client:
        from .service import standup_schedule

        text = standup_schedule(db, client)["time"]
    hh, mm = (int(x) for x in text.split(":"))
    return datetime.combine(today, datetime.min.time(), tzinfo=_tz()).replace(hour=hh, minute=mm)


def is_standup_day(day: date, db: Session | None = None, client: str | None = None) -> bool:
    """Whether `client` has a standup on `day` (the instance's days without a client)."""
    if db is not None and client:
        from .service import standup_schedule

        return _meets(standup_schedule(db, client), day)
    return day.weekday() in settings().weekday_numbers()


def _meets(schedule: dict, day: date) -> bool:
    if day.weekday() not in schedule["days"]:
        return False
    if schedule["every"] == 1 or not schedule["start"]:
        return True
    first = schedule["start"] - timedelta(days=schedule["start"].weekday())
    return ((day - timedelta(days=day.weekday()) - first).days // 7) % schedule["every"] == 0


def previous_standup(db: Session, client: str, today: date) -> date | None:
    """The client's last standup day before `today` (within ten weeks), if it has any."""
    from .service import standup_schedule

    sched = standup_schedule(db, client)
    if not sched["days"]:
        return None
    for back in range(1, 71):
        d = today - timedelta(days=back)
        if _meets(sched, d):
            return d
    return None


def daily(db: Session, client: str) -> bool:
    """A standup most working days: it covers the last working day, not a span since the last
    meeting."""
    from .service import standup_schedule

    sched = standup_schedule(db, client)
    return sched["every"] == 1 and len(sched["days"]) >= 4


def todays_notes(db: Session, client: str, now: datetime | None = None) -> dict:
    """What the today view and standup() show for today: the saved notes if there are any;
    otherwise the live draft. On a standup day past the cutoff, the draft is saved as the day's
    notes (it's what was said), so it stops changing."""
    tz = _tz()
    now = now or datetime.now(tz)
    today = now.astimezone(tz).date()
    name = client_name(db, client)
    saved = db.scalar(
        select(StandupNote).where(StandupNote.client == name, StandupNote.day == today)
    )
    if saved:
        return {"state": "saved", "notes": saved}
    d = draft(db, name, today)
    standup_day = is_standup_day(today, db, name) and has_standup(db, name)
    # A draft with nothing in it (no wins, no moves, nothing planned, nothing blocked) isn't
    # saved: there was nothing to say.
    said = any((d.get(k) or "").strip() for k in ("wins", "yesterday", "today")) or (
        (d.get("blockers") or "").strip() not in ("", "None.")
    )
    at = cutoff(today, db, name)
    if standup_day and said and now >= at and settings().free_text("standup_notes"):
        n = StandupNote(
            client=name,
            day=today,
            yesterday=d["yesterday"],
            today=d["today"],
            blockers=d["blockers"],
            wins=d["wins"],
            details=d.get("details") or "",
            saved_by=f"ledger (draft at {at:%H:%M})",
            saved_at=datetime.now(UTC),
        )
        try:
            with db.begin_nested():
                db.add(n)
        except (IntegrityError, OperationalError) as e:
            # Two requests at once past the cutoff: the other saved the same draft first. Its
            # row may not be visible here (MariaDB reads from this transaction's snapshot), and
            # on SQLite this write fails as "database is locked" (its snapshot is older than
            # that write). Either way the notes are what this request was saving.
            if isinstance(e, OperationalError) and "locked" not in str(e.orig):
                raise
            again = db.scalar(
                select(StandupNote).where(StandupNote.client == name, StandupNote.day == today)
            )
            return {"state": "saved", "notes": again or n}
        return {"state": "frozen", "notes": n}
    return {
        "state": "draft",
        "draft": d,
        "until": cutoff(today, db, name) if standup_day else None,
    }


def ticket_prefixes(db: Session, ids: list[int]) -> set[str]:
    """The ticket keys (ABC in ABC-42) these projects' handoffs have used."""
    found = db.scalars(
        select(Handoff.tracker_id)
        .where(Handoff.project_id.in_(ids or [0]), Handoff.tracker_id.is_not(None))
        .distinct()
    )
    return {t.split("-", 1)[0].upper() for t in found if t and "-" in t}


def uses_tickets(db: Session, ids: list[int]) -> bool:
    """Whether a client works in tickets at all: its standups and ticket views depend on it."""
    return bool(ticket_prefixes(db, ids))


def has_standup(db: Session, client: str) -> bool:
    """Whether a client has standups: it works in tickets, or it was given standup days of its
    own (a weekly meeting, say). A client without tickets has none unless given days."""
    from .service import standup_schedule

    sched = standup_schedule(db, client)
    if sched["own"]:
        return bool(sched["days"])
    return uses_tickets(db, [p.id for p in _client_projects(db, client)])


def _since(facts: dict) -> str:
    """How the "Yesterday" part is headed: "Yesterday" for one day, else "Since Mon Dec 7"."""
    if not facts.get("day") or not facts.get("until"):
        return "Yesterday"
    a, b = date.fromisoformat(facts["day"]), date.fromisoformat(facts["until"])
    return "Yesterday" if (b - a).days <= 1 else f"Since {a.strftime('%a %b %-d')}"
