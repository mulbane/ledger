"""Time per ticket from coding-session activity.

A hook sends every prompt and every finished reply; the server stamps the time and matches the
session's folder to a project by `projects.dirs`. Time is worked out by fixed rules
(`rules.time_blocks`), and anything entered or corrected by hand wins over it.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime, timedelta
from itertools import pairwise
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import settings
from .kept import kept
from .models import ActivityEvent, EnteredDay, Handoff, Meta, Project, TimeEntry
from .rules import (
    Block,
    branch_label,
    day_steps,
    possible_time,
    round_day,
    subtract,
    ticket_in_branch,
    tidy,
    time_blocks,
    unattended,
)
from .service import (
    NO_CLIENT,
    WriteRefused,
    branch_tickets,
    check_cap,
    check_text,
    log,
    meta_value,
    projects,
    sub_clients,
    writable,
)
from .service import tracker_id as _tracker_id
from .sources.claude_code import EVENTS

#: Every client at once: Today, Time and the week can show all of them together (#11).
ALL = "All clients"
BATCH_MAX = 2000


def _tz() -> ZoneInfo:
    return ZoneInfo(settings().timezone)


def _project_for(db: Session, folder: str) -> Project | None:
    folder = folder.strip().lower()
    for p in projects(db, include_archived=True):  # an archived client's folders stay its own
        if folder in {d.lower() for d in p.dirs or []}:
            return p
    return None


def _mine(db: Session, client: str | None) -> list[Project]:
    if client == ALL:
        return list(projects(db))
    # A client named explicitly may be archived (its time is still exported).
    return [
        p
        for p in projects(db, include_archived=True)
        if (p.client or NO_CLIENT) == (client or NO_CLIENT)
    ]


def mine(db: Session, client: str | None) -> list[Project]:
    """The projects a page about `client` covers: every project for ALL, and a client's own plus
    those of the clients that are part of it."""
    out = _mine(db, client)
    if client and client != ALL:
        for sub in sub_clients(db, client):
            out += _mine(db, sub)
    return out


def record(
    db: Session,
    *,
    dir: str,
    branch: str,
    session_id: str,
    event: str,
    at: datetime | None = None,
    source: str = "live",
    capped: bool = True,
    tickets: list | None = None,
) -> ActivityEvent | None:
    kind = EVENTS.get((event or "").strip())
    if not kind:
        raise WriteRefused("event must be prompt or stop.")
    folder = (dir or "").strip()[:200]
    sid = (session_id or "").strip()[:100]
    if not folder or not sid:
        raise WriteRefused("dir and session_id are required.")
    now = datetime.now(UTC)
    if capped:
        recent = db.scalar(
            select(func.count(ActivityEvent.id)).where(
                ActivityEvent.at >= now - timedelta(hours=1), ActivityEvent.source == "live"
            )
        )
        if recent >= settings().events_per_hour:
            raise WriteRefused("Too many activity events this hour.")
    when = at or now
    if db.scalar(
        select(ActivityEvent.id).where(
            ActivityEvent.session_id == sid, ActivityEvent.event == kind, ActivityEvent.at == when
        )
    ):
        return None  # already recorded
    p = _project_for(db, folder)
    tid = ticket_in_branch(branch)
    if tid and p and not branch_tickets(db, p.client):
        tid = None  # this client doesn't work in tickets: WORD-42 in a branch is just a name
    e = ActivityEvent(
        at=when,
        event=kind,
        session_id=sid,
        dir=folder,
        project_id=p.id if p else None,
        tracker_id=tid,
        branch_label=None if tid else branch_label(branch, ignore_ticket=True),
        source=source,
    )
    if kind == "prompt" and p and branch_tickets(db, p.client):
        e.prompt_ticket = _prompt_ticket(db, p, sid, when, tid, tickets)
    db.add(e)
    return e


def _prompt_ticket(db: Session, p: Project, sid: str, when: datetime, tid, tickets) -> str | None:
    """The ticket a prompt names (#78): the first of `tickets` (ids the hook found in the prompt,
    on the user's machine) whose prefix is one of the client's known tickets', so UTF-8 or
    ISO-9001 in a prompt isn't a ticket. A prompt naming none keeps what the session's last
    prompt named, while the branch's ticket is the same."""
    named = []
    for x in (tickets if isinstance(tickets, list) else [])[:3]:
        t = ticket_in_branch(str(x)[:20])
        if t and t not in named:
            named.append(t)
    if named:
        mine = [q.id for q in projects(db, include_archived=True) if q.client == p.client]
        known = {
            t.split("-")[0]
            for t in [
                *db.scalars(
                    select(ActivityEvent.tracker_id)
                    .where(
                        ActivityEvent.project_id.in_(mine), ActivityEvent.tracker_id.is_not(None)
                    )
                    .distinct()
                ),
                *db.scalars(
                    select(Handoff.tracker_id).where(Handoff.project_id.in_(mine)).distinct()
                ),
                tid or "",
            ]
            if t
        }
        for t in named:
            if t.split("-")[0] in known:
                return t
    last = db.scalars(
        select(ActivityEvent)
        .where(
            ActivityEvent.session_id == sid,
            ActivityEvent.event == "prompt",
            ActivityEvent.at < when,
        )
        .order_by(ActivityEvent.at.desc())
        .limit(1)
    ).first()
    if last is not None and last.tracker_id == tid and last.project_id == p.id:
        return last.prompt_ticket
    return None


def record_batch(db: Session, events: list[dict]) -> dict:
    """Events read from session transcripts by the importer: their own times, at most
    `backfill_days` back and not in the future. Already-recorded ones are skipped, so running it
    twice changes nothing."""
    if len(events) > BATCH_MAX:
        raise WriteRefused(f"At most {BATCH_MAX} events per batch.")
    now = datetime.now(UTC)
    days = settings().backfill_days
    added = skipped = 0
    for ev in events:
        try:
            at = datetime.fromisoformat(str(ev.get("at", "")).replace("Z", "+00:00"))
        except ValueError:
            skipped += 1
            continue
        if at.tzinfo is None or at > now + timedelta(minutes=5) or at < now - timedelta(days=days):
            skipped += 1
            continue
        try:
            e = record(
                db,
                dir=str(ev.get("dir") or ""),
                branch=str(ev.get("branch") or ""),
                session_id=str(ev.get("session_id") or ""),
                event=str(ev.get("event") or ""),
                at=at,
                source="import",
                capped=False,
                tickets=ev.get("tickets"),
            )
        except WriteRefused:
            e = None
        if e is None:
            skipped += 1
        else:
            added += 1
            db.flush()
    return {"added": added, "skipped": skipped}


def day_bounds(d: date) -> tuple[datetime, datetime]:
    start = datetime.combine(d, datetime.min.time(), tzinfo=_tz())
    return start, start + timedelta(days=1)


def day(db: Session, client: str | None, d: date) -> dict:
    """One day's time for a client: computed blocks (minus hand-entered time), entries, totals,
    and folders that matched no project. For ALL, or a client with clients of its own, each
    client's day is computed on its own and put together."""
    if client == ALL:
        return _day_group(db, d, sorted({p.client or NO_CLIENT for p in projects(db)}), ALL)
    subs = sub_clients(db, client) if client else []
    if subs:
        return _day_group(db, d, [client, *subs], client)
    return day_own(db, client, d)


def _carry_before(db: Session, client: str, d: date) -> float:
    """Minutes left over from rounding earlier days of d's week: exact minus what was billed. A
    day already entered counts what went into the tracker; a day copied from the tracker stands
    on its own (it was billed apart from what Ledger saw), so the carry starts again after it."""
    running = 0.0
    k = d - timedelta(days=d.weekday())
    while k < d:
        v = day_own(db, client, k, carry=running)
        entered = v.get("entered")
        if entered and entered.get("from_tracker"):
            running = 0.0
        elif entered and not entered["changed"]:
            running += v["exact_minutes"] - entered["minutes"]
        else:
            running += v["exact_minutes"] - v["minutes"]
        k += timedelta(days=1)
    return running


#: The live hook and the import record the same prompt or reply a moment apart.
SAME_EVENT = timedelta(seconds=5)


def unique_events(events) -> list:
    """Each prompt and finished reply once: the live hook's record and the import's record of
    the same one (same session and kind, seconds apart) count as one, the earlier kept."""
    out: list = []
    last: dict = {}
    for e in sorted(events, key=lambda e: (e.session_id, e.event, e.at)):
        k = (e.session_id, e.event)
        if k in last and e.at - last[k] <= SAME_EVENT:
            continue
        last[k] = e.at
        out.append(e)
    return sorted(out, key=lambda e: e.at)


def day_own(db: Session, client: str | None, d: date, carry: float | None = None) -> dict:
    """One client's own day, without the clients that are part of it: what goes into its time
    tracker. With the client's `round_carry` on, rounding leftovers from earlier days of the week
    are carried into this one."""
    # Once per page read (#105): a week asks for each day again for every later day's carry.
    return kept(("day", client, d, carry), lambda: _day_own(db, client, d, carry), copy=dict)


def _day_own(db: Session, client: str | None, d: date, carry: float | None) -> dict:
    s = settings()
    start, end = day_bounds(d)
    mine = _mine(db, client)
    ids = {p.id for p in mine}
    names = {p.id: p.name for p in mine}
    clients = {p.id: p.client or NO_CLIENT for p in mine}
    idle, max_reply = timedelta(minutes=s.idle_minutes), timedelta(minutes=s.max_reply_minutes)
    # A block can cross midnight (#100): its prompt before the day starts, or a reply or the next
    # prompt after it ends. Read far enough either way to see the whole block, then clip it to the
    # day; everything else about the day reads only the day's own events.
    reach = max(max_reply + idle, timedelta(hours=1))
    around = unique_events(
        db.scalars(
            select(ActivityEvent).where(
                ActivityEvent.at >= start - reach, ActivityEvent.at < end + reach
            )
        )
    )
    events = [e for e in around if start - timedelta(hours=1) <= e.at < end]
    unassigned: dict[str, int] = {}
    for e in events:
        if e.project_id is None and e.at >= start:
            unassigned[e.dir] = unassigned.get(e.dir, 0) + 1
    keyed = _keyed(around, ids, s.ticket_from_prompts)
    raw = time_blocks(keyed, start, end, idle=idle, max_reply=max_reply)
    all_entries = list(
        db.scalars(
            select(TimeEntry)
            .where(
                TimeEntry.project_id.in_(ids or [0]), TimeEntry.start < end, TimeEntry.end > start
            )
            .order_by(TimeEntry.start)
        )
    )
    entries = [t for t in all_entries if not t.proposed and not t.excluded]
    excluded = [t for t in all_entries if t.excluded]
    proposals = [t for t in all_entries if t.proposed]
    # Hand-entered stretches that overlap: the most recent replaces the earlier ones, so each
    # minute counts once. A not-billable stretch wins over a correction whichever came first
    # (#75); a day copied from the tracker (`exact`) keeps its minutes unless marked after it.
    pieces = []  # (entry, start, end)
    for t in entries:
        later = [
            (o.start, o.end)
            for o in entries + excluded
            if o is not t
            and ((o.excluded and not t.exact) or (o.created_at, o.id) > (t.created_at, t.id))
        ]
        for b in subtract([Block(None, max(t.start, start), min(t.end, end))], later):
            pieces.append((t, b.start, b.end))
    # What's shown, totalled and entered into a time tracker is in whole steps (quarter hours).
    rounding = _tracker(db, client) if client else {}
    step = rounding.get("round_minutes") or s.round_minutes
    mode = rounding.get("round_mode") or s.round_mode
    # Replies long after the latest prompt, with nobody asking anything: left out until kept
    # (#79). Off unless unattended_minutes is set.
    away = (
        unattended([e[:3] for e in keyed], raw, timedelta(minutes=s.unattended_minutes))
        if s.unattended_minutes
        else []
    )
    computed = tidy(
        subtract(
            raw, [(t.start, t.end) for t in entries + excluded] + [(b.start, b.end) for b in away]
        )
    )
    computed, pieces = _fold_leftovers(computed, pieces, raw, step / 2)
    checks = _correction_checks(entries, pieces, raw, excluded, start, end)
    rows = [
        {
            "kind": "computed",
            "project": names[b.key[0]],
            "client": clients[b.key[0]],
            "project_id": b.key[0],
            "tracker_id": b.key[1],
            "note": None,
            "start": b.start,
            "end": b.end,
            "minutes": b.minutes,
        }
        for b in computed
    ] + [
        {
            "kind": "entry",
            "id": t.id,
            "project": t.project.name,
            "client": t.project.client or NO_CLIENT,
            "project_id": t.project_id,
            "tracker_id": t.tracker_id,
            "note": t.note,
            "start": a,
            "end": b,
            "minutes": (b - a).total_seconds() / 60,
            "exact": bool(getattr(t, "exact", False)),
        }
        for t, a, b in pieces
    ]
    exact = sum(r["minutes"] for r in rows)
    if client and db.scalar(
        select(EnteredDay.from_tracker).where(EnteredDay.client == client, EnteredDay.day == d)
    ):
        carry = 0.0  # a day copied from the tracker: Ledger's own record, rounded on its own
    if carry is None:
        carry = (
            _carry_before(db, client, d)
            if client and mode != "each" and rounding.get("round_carry")
            else 0.0
        )
    exact_rows = rows

    def rounded(how: str, left: float) -> list[dict]:
        return round_day(
            exact_rows,
            step,
            how,
            until=end,
            join_gap=s.join_gap_minutes,
            drop_under_half=s.drop_under_half,
            carry=left,
        )

    rows = rounded(mode, carry)
    left = carry
    if client:
        # A day already entered stays as it was entered: a change of rounding (a new mode,
        # carrying leftovers) isn't a change of work.
        was = db.scalar(select(EnteredDay).where(EnteredDay.client == client, EnteredDay.day == d))
        if was is not None and was.rows_hash != rows_hash(rows):
            for how, left in ((mode, 0.0), ("each", 0.0)):
                old = rounded(how, left)
                if was.rows_hash == rows_hash(old):
                    rows, mode, left = old, how, 0.0
                    break
    rows.sort(key=lambda r: r["start"])
    noted: set[int] = set()
    for r in rows:  # say it once per correction, on its first row
        c = checks.get(r.get("id")) if r["kind"] == "entry" else None
        if c and r["id"] not in noted:
            noted.add(r["id"])
            over = c["billed"] - c["worked"] >= step and c["worked"] > 0
            r["worked_inside"] = c["worked"] if over else None
            r["skips"] = c["skips"]
            r["raised_total"] = _raised(exact_rows, c, step, mode, left)
    mine_events = [e for e in events if e.project_id in ids]
    for r in rows:
        # Computed time takes its ticket from the branch that was checked out, which may not be
        # what the work was (a review of someone else's PR, an unrelated fix): worth checking.
        r["ticket_from"] = "entered" if r["kind"] == "entry" else "branch"
        r.setdefault("worked_start", r["start"])
        r.setdefault("worked_end", r["end"])
        if r["kind"] == "computed":
            # What the session's prompts named while this was worked (#78): with
            # ticket_from_prompts on, the row's own ticket may be one of them.
            asked = [
                e
                for e in mine_events
                if e.event == "prompt"
                and e.project_id == r["project_id"]
                and r["worked_start"] <= e.at < r["worked_end"]
            ]
            if any(e.prompt_ticket == r["tracker_id"] != e.tracker_id for e in asked):
                r["ticket_from"] = "prompt"
            r["prompts_named"] = sorted(
                {e.prompt_ticket for e in asked if e.prompt_ticket} - {r["tracker_id"]}
            )
    for r in rows:  # time without a ticket: say which branch it came from, when that's safe to say
        if r["kind"] == "computed" and not r["tracker_id"]:
            labels = [
                e.branch_label
                for e in mine_events
                if e.project_id == r["project_id"]
                and not e.tracker_id
                and e.branch_label
                and r["start"] - timedelta(minutes=s.round_minutes) <= e.at <= r["end"]
            ]
            r["branch"] = max(set(labels), key=labels.count) if labels else None
    possible = _possible(db, d, mine_events, rows, all_entries, names, start, end, raw)
    plain = [e[:3] for e in keyed]
    possible = _unattended(db, d, plain, away, entries + excluded, names) + possible
    totals: dict[tuple, float] = {}
    untracked: dict[str, list[str]] = {}  # project -> notes of time without a ticket
    for r in rows:
        k = (r["project"], r["tracker_id"])
        totals[k] = totals.get(k, 0) + r["minutes"]
        if not r["tracker_id"]:
            # What the time without a ticket was: its note, or the branch it was on.
            label = r.get("note") or (
                f"on {r['branch']}"
                if r.get("branch") and r["branch"] != "another branch"
                else "on a branch without a ticket"
            )
            if label not in untracked.get(r["project"], []):
                untracked.setdefault(r["project"], []).append(label)
    result = {
        "day": d,
        "client": client,
        "rows": rows,
        "totals": sorted(totals.items(), key=lambda kv: -kv[1]),
        "untracked": {p: ", ".join(n) for p, n in untracked.items()},
        "minutes": sum(r["minutes"] for r in rows),
        "exact_minutes": exact,
        "round_minutes": step,
        "round_mode": mode,
        "unassigned": unassigned,
        "proposals": proposals,
        "possible": possible,
        "excluded": excluded,
        "corrections": checks,
        "imported": sum(1 for e in events if e.source == "import" and e.project_id in ids),
        "tracker": _tracker(db, client),
        "work_hash": work_hash(exact_rows),
        "entered": entered_status(db, client, d, rows, work_hash(exact_rows))
        if client != ALL and _tracker(db, client)["name"]
        else None,
        "by_client": _by_client(rows),
        "projects": sorted(mine, key=lambda p: (p.priority, p.name)),
    }
    if result["entered"]:
        # Entered: what's left uncertain isn't a to-do any more. It's kept, out of the way, as
        # time that may have been work but wasn't billed.
        result["not_billed"], result["possible"] = result["possible"], []
    else:
        result["not_billed"] = []
    return result


#: How close a leftover must be to the correction that cut it to count as touching it.
TOUCH = timedelta(minutes=1)


def _fold_leftovers(computed, pieces, raw, under: float):
    """A correction that cuts a computed stretch can leave a few minutes of it on the old
    ticket, which rounding could then bill as a whole step. Such a leftover, shorter than
    `under` minutes (half a step), joins the correction that cut it (#76). A copy of the tracker
    (`exact`) keeps its own minutes, so it takes nothing."""
    pieces = list(pieces)
    kept = []
    for c in computed:
        home = None
        if c.minutes < under:
            for i, (t, a, b) in enumerate(pieces):
                touches = abs(c.end - a) <= TOUCH or abs(c.start - b) <= TOUCH
                cut = any(
                    k.key == c.key
                    and k.start <= c.start
                    and c.end <= k.end
                    and k.start < b
                    and a < k.end
                    for k in raw
                )
                if not t.exact and touches and cut:
                    home = i
                    break
        if home is None:
            kept.append(c)
        else:
            t, a, b = pieces[home]
            pieces[home] = (t, min(a, c.start), max(b, c.end))
    return kept, pieces


def _overlap(a: datetime, b: datetime, c: datetime, d: datetime) -> float:
    return max((min(b, d) - max(a, c)).total_seconds() / 60, 0.0)


def _correction_checks(entries, pieces, raw, excluded, start, end) -> dict[int, dict]:
    """For each correction (a hand entry, not a copy of the tracker): the minutes it bills, the
    minutes worked inside them by the computed record, and the not-billable stretches it leaves
    out. A correction that bills well over what was worked is worth saying so (#75)."""
    out: dict[int, dict] = {}
    for t in entries:
        if t.exact:
            continue
        mine = [(a, b) for e, a, b in pieces if e is t]
        a0, b0 = max(t.start, start), min(t.end, end)
        out[t.id] = {
            "billed": sum((b - a).total_seconds() / 60 for a, b in mine),
            "worked": sum(_overlap(a, b, k.start, k.end) for a, b in mine for k in raw),
            "skips": [
                (max(x.start, a0), min(x.end, b0))
                for x in sorted(excluded, key=lambda x: x.start)
                if x.start < b0 and a0 < x.end
            ],
        }
    return out


def _raised(exact_rows, c: dict, step: int, mode: str, carry: float) -> float | None:
    """How far a correction raised the day's rounded total, when that's more than the minutes
    it added (what it bills over what was worked inside it): the rest came from rounding (#77).
    None otherwise, and for mode "each", which doesn't round the day's total."""
    added = c["billed"] - c["worked"]
    if mode == "each" or added <= 0:
        return None
    total = sum(r["minutes"] for r in exact_rows if not r.get("exact"))
    before = day_steps(total - added, step, mode, carry)
    raised = (day_steps(total, step, mode, carry) - before) * step
    return raised if raised - added >= 1 else None


def correction_check(db: Session, entry: TimeEntry) -> dict:
    """What a correction just entered does to its day: `worked_inside` (minutes worked inside it
    when it bills a step or more over them, else None) and `skips` (not-billable stretches it
    leaves out). For the message shown when it's saved."""
    db.flush()
    d = entry.start.astimezone(_tz()).date()
    v = day_own(db, entry.project.client, d)
    c = v["corrections"].get(entry.id)
    if c is None:
        return {"worked_inside": None, "skips": [], "billed": 0.0, "raised_total": None}
    over = c["worked"] > 0 and c["billed"] - c["worked"] >= v["round_minutes"]
    row = next((r for r in v["rows"] if r.get("id") == entry.id and "raised_total" in r), {})
    return {
        "worked_inside": c["worked"] if over else None,
        "skips": c["skips"],
        "billed": c["billed"],
        "added": c["billed"] - c["worked"],
        "raised_total": row.get("raised_total"),
    }


def correction_note(check: dict) -> str:
    """The check as a sentence or two, empty when there's nothing to say."""
    tz = _tz()

    def hm(m: float) -> str:
        return f"{int(m // 60)}h {int(m % 60):02d}m"

    parts = []
    if check["worked_inside"] is not None:
        parts.append(
            f"It bills {hm(check['billed'])}; {hm(check['worked_inside'])} was worked inside it."
        )
    if check.get("raised_total"):
        parts.append(
            f"It raised the day's total by {hm(check['raised_total'])} through rounding, though"
            f" it added {hm(max(check['added'], 0))}. To move time to another ticket, correct"
            " the times it was worked, not its billed ones."
        )
    if check["skips"]:
        spans = ", ".join(
            f"{a.astimezone(tz):%H:%M}-{b.astimezone(tz):%H:%M}" for a, b in check["skips"]
        )
        parts.append(f"It leaves out {spans}, marked not billable.")
    return " ".join(parts)


def _dismissed_key(d: date) -> str:
    return f"dismissed:{d.isoformat()}"


def _dismissed(db: Session, d: date) -> list[str]:
    value = meta_value(db, _dismissed_key(d))
    return json.loads(value) if value else []


def _possible(db, d, events, rows, entries, names, start, end, raw=()) -> list[dict]:
    """Possible time for the day (see rules.possible_time), minus what was dropped before.
    Counted time is both the billed rows and the time actually worked (`raw`), so the edge of a
    worked stretch that rounding moved isn't mistaken for uncounted work."""
    s = settings()
    if not s.possible_gap_minutes:
        return []
    billed = [(r["start"], r["end"]) for r in rows]
    # Worked stretches that ended up billed (rounding may have moved their edges); ones dropped
    # for being too short are exactly what possible time is about, so they don't count.
    worked = [(b.start, b.end) for b in raw if any(b.start < e and a < b.end for a, e in billed)]
    counted = billed + worked + [(t.start, t.end) for t in entries]
    found = possible_time(
        [(e.at, e.event, (e.project_id, e.tracker_id)) for e in events],
        counted,
        start,
        end,
        max_gap=timedelta(minutes=s.possible_gap_minutes),
        step=s.round_minutes,
    )
    # What was dropped stays dropped, whatever shape the block takes later: each drop is a
    # stretch of time (its id), cut out of any possible time of that project it overlaps.
    gone: dict[int, list[tuple]] = {}
    for key in _dismissed(db, d):
        parsed = _parse_possible(key)
        if parsed:
            gone.setdefault(parsed[2], []).append((parsed[0], parsed[1]))
    q = timedelta(minutes=s.round_minutes)
    by_project: dict[int, list] = {}
    for e in events:
        by_project.setdefault(e.project_id, []).append(e)
    out = []
    for p in found:
        pid, tid = p["key"]
        for piece in subtract([Block(p["key"], p["start"], p["end"])], gone.get(pid, [])):
            if piece.end - piece.start < q:
                continue
            mine = by_project.get(pid, [])
            before = max((e.at for e in mine if e.at <= piece.start), default=None)
            after = min((e.at for e in mine if e.at >= piece.end), default=None)
            inside = sorted(e.at for e in mine if piece.start < e.at < piece.end)
            marks = [x for x in [before, *inside, after] if x is not None]
            quiet = max(
                ((b2 - a2).total_seconds() / 60 for a2, b2 in pairwise(marks)),
                default=(piece.end - piece.start).total_seconds() / 60,
            )
            out.append(
                {
                    "id": _possible_id(piece.start, piece.end, pid),
                    "project": names[pid],
                    "project_id": pid,
                    "tracker_id": tid,
                    "start": piece.start,
                    "end": piece.end,
                    "minutes": (piece.end - piece.start).total_seconds() / 60,
                    # Its own prompts, not the whole session's.
                    "prompts": sum(
                        1 for e in mine if e.event == "prompt" and piece.start <= e.at < piece.end
                    ),
                    # What to decide from: the last activity before it, the first after it,
                    # and the longest quiet stretch in between (minutes).
                    "before": before,
                    "after": after,
                    "quiet_minutes": round(quiet),
                }
            )
    return out


def _keyed(events, ids, from_prompts: bool) -> list[tuple]:
    """Activity as (at, kind, (project, ticket), session) for time_blocks. The ticket is the
    branch's, or with `from_prompts` the one the session's prompts named (a reply goes with its
    prompt)."""
    out, named = [], {}
    for e in sorted(events, key=lambda e: e.at):
        if e.project_id not in ids:
            continue
        tid = e.tracker_id
        if from_prompts:
            if e.event == "prompt":
                named[e.session_id] = e.prompt_ticket
            tid = named.get(e.session_id) or tid
        out.append((e.at, e.event, (e.project_id, tid), e.session_id))
    return out


def _unattended(db, d, events, away, entries, names) -> list[dict]:
    """Unattended stretches still to decide: not covered by time entered or marked not billable,
    and not dropped before. Kept or dropped like possible time (same ids, same settle_possible)."""
    gone = {}
    for key in _dismissed(db, d):
        parsed = _parse_possible(key)
        if parsed:
            gone.setdefault(parsed[2], []).append((parsed[0], parsed[1]))
    taken = [(t.start, t.end) for t in entries]
    out = []
    for b in away:
        pid, tid = b.key
        for piece in subtract([b], taken + gone.get(pid, [])):
            if piece.minutes < 1:
                continue
            asked = max(
                (at for at, kind, k in events if kind == "prompt" and k == b.key and at <= b.start),
                default=None,
            )
            out.append(
                {
                    "id": _possible_id(piece.start, piece.end, pid),
                    "unattended": True,
                    "project": names[pid],
                    "project_id": pid,
                    "tracker_id": tid,
                    "start": piece.start,
                    "end": piece.end,
                    "minutes": piece.minutes,
                    "prompts": 0,
                    # The prompt it all followed, and how many replies finished since.
                    "asked": asked,
                    "replies": sum(
                        1
                        for at, kind, k in events
                        if kind == "stop" and k == b.key and piece.start < at <= piece.end
                    ),
                    "before": asked,
                    "after": None,
                    "quiet_minutes": 0,
                }
            )
    return out


def _possible_id(start: datetime, end: datetime, project_id: int) -> str:
    return f"{int(start.timestamp())}-{int(end.timestamp())}-{project_id}"


def _parse_possible(key: str) -> tuple[datetime, datetime, int] | None:
    """A possible block's id says what it covers (start-end-project), so it stays usable after
    the day changes around it."""
    try:
        a, b, pid = (int(x) for x in str(key).split("-"))
    except ValueError:
        return None
    return datetime.fromtimestamp(a, UTC), datetime.fromtimestamp(b, UTC), pid


def settle_possible(
    db: Session, client: str | None, d: date, key: str, keep: bool, tracker_id: str | None = None
) -> str:
    """Keep possible time (as time entered by hand, with its ticket or another) or drop it (it
    won't be suggested again, even if the day's time changes around it). The id says which
    stretch it is, so it works even after the day was reloaded. Returns what was done."""
    parsed = _parse_possible(key)
    start, end = day_bounds(d)
    if not parsed or not (start <= parsed[0] < parsed[1] <= end):
        raise WriteRefused(
            f"{key!r} isn't possible time on {d.isoformat()}: use an id time_day gave."
        )
    a, b, pid = parsed
    # The page lists the possible time of the clients inside this one too (#104).
    shown = {p.id: p for p in mine(db, client)}
    if pid not in shown:
        raise WriteRefused(f"{key!r} isn't {client}'s time.")
    if keep:
        ticket = tracker_id
        if not ticket:
            for p in day(db, client, d)["possible"]:
                if p["project_id"] == pid and p["start"] < b and a < p["end"]:
                    ticket = p["tracker_id"]
                    break
        add_entry(db, shown[pid].name, a, b, ticket, None)
        return "kept"
    row = db.get(Meta, _dismissed_key(d))
    gone = [*_dismissed(db, d), key]
    if row is None:
        db.add(Meta(key=_dismissed_key(d), value=json.dumps(gone)))
    else:
        row.value = json.dumps(gone)
    return "dropped"


def settle_day(db: Session, client: str, d: date, decisions: list[dict], *, source: str) -> dict:
    """The day's check in one go, after the user's OK: each decision is one of
      {"possible": id, "keep": true|false, "ticket": optional}  keep or drop possible time;
      {"project", "start", "end", "ticket"?, "note"?}            correct a stretch;
      {"start", "end", "not_billable": reason}                   not billable.
    Times are ISO with a timezone. All or nothing: if one is refused, none is applied."""
    if not decisions:
        raise WriteRefused("Nothing to settle: send the decisions.")
    done = {"kept": 0, "dropped": 0, "corrected": 0, "not_billable": 0}
    for i, x in enumerate(decisions, 1):
        try:
            if "possible" in x:
                r = settle_possible(
                    db, client, d, x["possible"], bool(x.get("keep")), x.get("ticket") or None
                )
                done[r] += 1
            elif x.get("not_billable"):
                exclude(
                    db,
                    client,
                    datetime.fromisoformat(x["start"]),
                    datetime.fromisoformat(x["end"]),
                    x["not_billable"],
                )
                done["not_billable"] += 1
            else:
                add_entry(
                    db,
                    x["project"],
                    datetime.fromisoformat(x["start"]),
                    datetime.fromisoformat(x["end"]),
                    x.get("ticket") or None,
                    x.get("note") or None,
                )
                done["corrected"] += 1
            db.flush()
        except (KeyError, ValueError, LookupError, WriteRefused) as e:
            raise WriteRefused(f"Decision {i} wasn't applied, so none were: {e}") from None
    log(db, source, "settle day", None, f"{client} {d.isoformat()}: {done}")
    return done


def to_settle(view: dict) -> dict:
    """What has to be settled before a day is entered into a time tracker. (Folders that match
    no project aren't any one client's, so they're listed but don't block.)"""
    untagged = [r for r in view["rows"] if not r["tracker_id"] and not r.get("note")]
    return {
        "possible": len(view["possible"]),
        "without_ticket": len(untagged),
        "proposals": len(view["proposals"]),
    }


def _aware(start: datetime, end: datetime) -> None:
    """Refuse times without a timezone: they would be read as UTC, hours off local time."""
    if start.tzinfo is None or end.tzinfo is None:
        raise WriteRefused("start and end need a timezone, e.g. 2026-01-15T09:30:00+00:00.")


def add_entry(
    db: Session,
    project: str,
    start: datetime,
    end: datetime,
    tracker_id: str | None = None,
    note: str | None = None,
    exact: bool = False,
) -> TimeEntry:
    """Time entered or corrected by hand. `exact`: copied from the time tracker as it is there
    (a day entered before Ledger knew about it), so its minutes are kept, never rounded."""
    _aware(start, end)
    if end <= start:
        raise WriteRefused("The end must be after the start.")
    if end - start > timedelta(hours=12):
        raise WriteRefused("One entry can be at most 12 hours.")
    tid = _tracker_id(tracker_id, required=False)
    if note:
        check_text("note", note, limit=140)
    p = writable(db, project)
    t = TimeEntry(
        project=p,
        tracker_id=tid,
        note=(note or "").strip() or None,
        start=start,
        end=end,
        exact=exact,
    )
    db.add(t)
    return t


def propose(
    db: Session,
    project: str,
    start: datetime,
    end: datetime,
    tracker_id: str | None = None,
    note: str | None = None,
) -> TimeEntry:
    """A session's `record_time`: time it knows of but couldn't record. A proposal, shown on the
    day page to keep or drop; it counts only once kept."""
    _aware(start, end)
    if end > datetime.now(UTC) + timedelta(minutes=5):
        raise WriteRefused("Time can't be in the future.")
    t = add_entry(db, project, start, end, tracker_id, note)
    t.proposed = True
    return t


def exclude(
    db: Session, client: str, start: datetime, end: datetime, reason: str
) -> list[TimeEntry]:
    """Time that isn't billable: it wins over computed time like any entry, but counts as nothing
    and is never entered into a time tracker. For a client with clients inside it, the stretch
    isn't billable for any of them: one entry each, as each client's time is its own (#104)."""
    _aware(start, end)
    if end <= start:
        raise WriteRefused("The end must be after the start.")
    reason = " ".join((reason or "").split())
    if not reason:
        raise WriteRefused("Say why it isn't billable.")
    check_text("reason", reason, limit=140)
    firsts = [own[0] for c in [client, *sub_clients(db, client)] if (own := _mine(db, c))]
    if not firsts:
        raise LookupError(f"No projects for client {client!r}.")
    out = [TimeEntry(project=p, note=reason, start=start, end=end, excluded=True) for p in firsts]
    db.add_all(out)
    return out


def remove(db: Session, entry_id: int, *, source: str) -> None:
    """Remove a hand entry: a correction, a not-billable stretch, or a proposal (dropped).
    Computed time can't be removed, only corrected or excluded."""
    t = db.get(TimeEntry, int(entry_id))
    if t is None:
        raise WriteRefused(f"No time entry #{entry_id}.")
    check_cap(db, source)
    log(db, source, "remove time", t.project.name, f"#{t.id} {t.start:%Y-%m-%d %H:%M}")
    db.delete(t)


def keep(db: Session, entry_id: int, keep_it: bool) -> None:
    t = db.get(TimeEntry, entry_id)
    if t is None or not t.proposed:
        raise WriteRefused("That isn't a proposal waiting for you.")
    if keep_it:
        t.proposed = False
    else:
        db.delete(t)


def assign(db: Session, folder: str, project: str) -> int:
    """A folder that matched nothing belongs to `project`: remembered on the project, and its
    time and tokens, past and future, move with it."""
    p = writable(db, project)
    dirs = list(p.dirs or [])
    if folder.lower() not in {d.lower() for d in dirs}:
        p.dirs = [*dirs, folder]
    moved = 0
    for e in db.scalars(
        select(ActivityEvent).where(
            ActivityEvent.project_id.is_(None), func.lower(ActivityEvent.dir) == folder.lower()
        )
    ):
        e.project_id = p.id
        moved += 1
    from .tokenuse import claim

    claim(db, [folder], p.id)  # and its tokens
    return moved


# ---- entered into a time tracker -----------------------------------------------------------


def work_hash(exact_rows: list[dict]) -> str:
    """The work a day is made from: its exact pieces before rounding. Unchanged, the day's work
    is unchanged, whatever the rounding (its mode, or its rules in a later release) does now."""
    return rows_hash(sorted(exact_rows, key=lambda r: (r["start"], r["end"])))


def rows_hash(rows: list[dict]) -> str:
    text = "|".join(
        f"{r['start'].isoformat()},{r['end'].isoformat()},{r['project']},{r['tracker_id']},"
        f"{r['note']}"
        for r in rows
    )
    return hashlib.sha256(text.encode()).hexdigest()


def _by_client(rows: list[dict]) -> list[tuple[str, float]]:
    """Minutes per client, most first."""
    out: dict[str, float] = {}
    for r in rows:
        out[r["client"]] = out.get(r["client"], 0) + r["minutes"]
    return sorted(out.items(), key=lambda kv: -kv[1])


def _day_group(db: Session, d: date, clients: list[str], label: str) -> dict:
    """Several clients' days, each computed on its own (as it's entered into a time tracker) and
    put together: All, or a client with its sub-clients, is always exactly the sum."""
    views = [day_own(db, c, d) for c in clients]
    if not views:
        views = [day_own(db, None, d)]
    rows = sorted((r for v in views for r in v["rows"]), key=lambda r: r["start"])
    untracked: dict[str, str] = {}
    for v in views:
        untracked.update(v["untracked"])
    return {
        "day": d,
        "client": label,
        "rows": rows,
        "totals": sorted((t for v in views for t in v["totals"]), key=lambda kv: -kv[1]),
        "untracked": untracked,
        "minutes": sum(v["minutes"] for v in views),
        "exact_minutes": sum(v["exact_minutes"] for v in views),
        "round_minutes": views[0]["round_minutes"]
        if len({v["round_minutes"] for v in views}) == 1
        else None,
        "round_mode": views[0]["round_mode"]
        if len({v["round_mode"] for v in views}) == 1
        else None,
        "unassigned": views[0]["unassigned"],
        "proposals": [p for v in views for p in v["proposals"]],
        "possible": [p for v in views for p in v["possible"]],
        "not_billed": [p for v in views for p in v["not_billed"]],
        "excluded": [x for v in views for x in v["excluded"]],
        "corrections": {k: c for v in views for k, c in v["corrections"].items()},
        "imported": sum(v["imported"] for v in views),
        "tracker": None,
        "entered": None,
        "projects": sorted(
            (p for v in views for p in v["projects"]), key=lambda p: (p.priority, p.name)
        ),
        "by_client": sorted(
            ((c, v["minutes"]) for c, v in zip(clients, views, strict=False) if v["minutes"]),
            key=lambda kv: -kv[1],
        ),
    }


def _tracker(db: Session, client: str | None) -> dict:
    from . import tracker

    return tracker.get(db, client) if client and client != ALL else {"name": ""}


def entered_status(
    db: Session, client: str | None, d: date, rows: list[dict], work: str | None = None
) -> dict | None:
    t = db.scalar(
        select(EnteredDay).where(EnteredDay.client == (client or ""), EnteredDay.day == d)
    )
    if t is None:
        return None
    tz = _tz()
    entries = []
    for e in json.loads(t.entries) if t.entries else []:
        s, en = datetime.fromisoformat(e["start"]), datetime.fromisoformat(e["end"])
        entries.append({**e, "start": s.astimezone(tz), "end": en.astimezone(tz)})
    # A day copied from the tracker is what the tracker says; Ledger's record is evidence. A
    # day entered from Ledger's rows changed only if its work did: the same work rounded anew
    # (a new rounding mode, or a release that rounds differently) isn't a change.
    changed = (
        not t.from_tracker
        and t.rows_hash != rows_hash(rows)
        and not (t.work_hash and work and t.work_hash == work)
    )
    went = {(e["start"], e["end"]) for e in entries}
    return {
        "entered_at": t.entered_at,
        "by": t.entered_by,
        "minutes": t.minutes,
        "entries": entries,
        "from_tracker": bool(t.from_tracker),
        "changed": changed,
        # Ledger's rows now that aren't what went in, to say what changed.
        "differs": [
            {"start": r["start"].astimezone(tz), "end": r["end"].astimezone(tz)}
            for r in rows
            if (r["start"].astimezone(tz), r["end"].astimezone(tz)) not in went
        ]
        if changed
        else [],
    }


ENTRY_MAX = 60


def _clean_entries(entries: list[dict], d: date) -> list[dict]:
    """A tracker's entries for one day, checked: ISO start and end with a timezone, the
    project and description as the tracker has them."""
    if not isinstance(entries, list) or not entries:
        raise WriteRefused("entries: a list of {start, end, project, description}.")
    if len(entries) > ENTRY_MAX:
        raise WriteRefused(f"At most {ENTRY_MAX} entries in a day.")
    out = []
    for e in entries:
        try:
            s = datetime.fromisoformat(str(e["start"]))
            en = datetime.fromisoformat(str(e["end"]))
        except (KeyError, ValueError):
            raise WriteRefused("Each entry needs start and end as ISO times.") from None
        if s.tzinfo is None or en.tzinfo is None:
            raise WriteRefused("Entry times need a timezone, e.g. 2026-01-15T09:30:00-05:00.")
        if en <= s or en - s > timedelta(hours=24):
            raise WriteRefused("An entry's end must be after its start, within a day.")
        project = " ".join(str(e.get("project") or "").split())[:100]
        description = " ".join(str(e.get("description") or "").split())[:200]
        for field, text in (("project", project), ("description", description)):
            if text:
                check_text(field, text, limit=200)
        out.append(
            {
                "start": s.isoformat(),
                "end": en.isoformat(),
                "minutes": round((en - s).total_seconds() / 60, 2),
                "project": project,
                "description": description,
            }
        )
    return sorted(out, key=lambda x: x["start"])


def mark_entered(
    db: Session,
    client: str,
    d: date,
    *,
    source: str,
    settled: bool = False,
    entries: list[dict] | None = None,
) -> EnteredDay:
    """A session entered this day into the client's time tracker: remembered with a copy of what
    went in. A day with anything left to settle (possible time, time without a ticket,
    proposals) is refused unless the user said to enter it as it is (`settled`).

    With `entries` (start, end, project, description, as the tracker shows them), the day is
    copied from the tracker as it is there: for a day entered before Ledger knew about it, or
    entered differently. Nothing of Ledger's own record changes; it stays as evidence."""
    if client == ALL:
        raise WriteRefused("Enter one client's day at a time: name the client.")
    if not _tracker(db, client)["name"]:
        raise WriteRefused(
            f"No time tracker is set for {client}: set one on the Projects page or with "
            "`ledger client tracker`."
        )
    view = day_own(db, client, d)
    copied = _clean_entries(entries, d) if entries is not None else None
    if copied is None and not view["rows"]:
        raise WriteRefused("There's no time on that day to have entered.")
    open_ = {k: v for k, v in to_settle(view).items() if v}
    if open_ and not settled and copied is None:
        listed = ", ".join(f"{v} {k.replace('_', ' ')}" for k, v in open_.items())
        raise WriteRefused(
            f"{d} still has {listed}. Go through them with the user first (keep or drop "
            "possible time, give untagged time a ticket), or pass settled=true if they said to "
            "enter the day as it is."
        )
    from_tracker = copied is not None
    if copied is None:  # what went in is Ledger's rows: keep a copy as they were
        from . import tracker as _tr
        from .work import titles as _titles

        tr = _tracker(db, client)
        titles = _titles(db, list({r["project_id"] for r in view["rows"]}))
        copied = [
            {
                "start": r["start"].isoformat(),
                "end": r["end"].isoformat(),
                "minutes": r["minutes"],
                "project": (tr.get("projects") or {}).get(r["project"], r["project"]),
                "description": _tr.describe(
                    tr if tr.get("description") else {"description": _tr.DEFAULT_DESCRIPTION},
                    ticket=r["tracker_id"],
                    title=titles.get((r["project_id"], r["tracker_id"])),
                    note=r["note"],
                    project=r["project"],
                ),
            }
            for r in view["rows"]
        ]
    check_cap(db, source)
    t = db.scalar(
        select(EnteredDay).where(EnteredDay.client == (client or ""), EnteredDay.day == d)
    )
    if t is None:
        t = EnteredDay(client=client or "", day=d)
        db.add(t)
    if not from_tracker:
        t.minutes, t.rows_hash, t.from_tracker = view["minutes"], rows_hash(view["rows"]), False
        t.work_hash = view["work_hash"]
    else:
        t.minutes = sum(e["minutes"] for e in copied)
        t.rows_hash, t.from_tracker, t.work_hash = "", True, None
    t.entries = json.dumps(copied)
    t.entered_by, t.entered_at = source, datetime.now(UTC)
    log(db, source, "entered", None, f"{client} {d}")
    return t


def keep_entered(db: Session, client: str, d: date, *, source: str) -> EnteredDay:
    """A day shown as changed since it was entered, kept as it was entered: what's in the
    tracker stands, and the work as it is now counts as what it was made from. Nothing in the
    tracker's copy changes; the day stops showing as changed until its work changes again."""
    if client == ALL:
        raise WriteRefused("Keep one client's day at a time: name the client.")
    t = db.scalar(select(EnteredDay).where(EnteredDay.client == client, EnteredDay.day == d))
    if t is None:
        raise WriteRefused(f"{d} isn't entered for {client} yet: mark it as entered instead.")
    if not t.from_tracker:
        check_cap(db, source)
        t.work_hash = day_own(db, client, d)["work_hash"]
        log(db, source, "kept as entered", None, f"{client} {d}")
        _UNENTERED.clear()
    return t


def for_session(view: dict, titles: dict | None = None) -> dict:
    """A day as a session needs it to enter into the client's time tracker: where it goes, and
    one row per entry with local times, the tracker's project and the description to use."""
    from . import tracker as _tr

    tz = _tz()
    titles = titles or {}
    tr = view.get("tracker") or {"name": "", "where": "", "projects": {}, "description": ""}
    return {
        "client": view["client"],
        "date": view["day"].isoformat(),
        "total": f"{int(view['minutes'] // 60)}h {int(view['minutes'] % 60):02d}m",
        "tracker": {"name": tr["name"], "where": tr.get("where", "")},
        "already_entered": view["entered"],
        "rows": [
            {
                "start": r["start"].astimezone(tz).strftime("%H:%M"),
                "end": r["end"].astimezone(tz).strftime("%H:%M"),
                "minutes": round(r["minutes"]),
                "project": r["project"],
                "ticket": r["tracker_id"],
                "note": r["note"],
                # Where it goes and what it says, in the client's tracker.
                "tracker_project": (tr.get("projects") or {}).get(r["project"], r["project"]),
                "description": _tr.describe(
                    tr if tr.get("description") else {"description": _tr.DEFAULT_DESCRIPTION},
                    ticket=r["tracker_id"],
                    title=titles.get((r["project_id"], r["tracker_id"])),
                    note=r["note"],
                    project=r["project"],
                ),
                # Hand-entered rows can be removed with remove_time(id); computed ones can't.
                "id": r.get("id"),
                # A correction: minutes worked inside it, when it bills a step or more over them,
                # and the not-billable stretches it leaves out (#75).
                "worked_inside": round(r["worked_inside"]) if r.get("worked_inside") else None,
                "skips_not_billable": [
                    f"{a.astimezone(tz):%H:%M}-{b.astimezone(tz):%H:%M}"
                    for a, b in r.get("skips") or []
                ],
                # "branch": the ticket is the checked-out branch's; check it against what the
                # work was. "entered": a person or session gave it.
                "ticket_from": r.get("ticket_from", "branch" if not r.get("id") else "entered"),
                # Other tickets the session's prompts named while this was worked (#78).
                "prompts_named": r.get("prompts_named") or [],
                # When the minutes really fell (billed rows sit on whole steps).
                "worked": (
                    f"{r.get('worked_start', r['start']).astimezone(tz):%H:%M}"
                    f"-{r.get('worked_end', r['end']).astimezone(tz):%H:%M}"
                ),
            }
            for r in view["rows"]
        ],
        "proposals": [
            {
                "id": p.id,
                "start": p.start.astimezone(tz).strftime("%H:%M"),
                "end": p.end.astimezone(tz).strftime("%H:%M"),
                "ticket": p.tracker_id,
                "note": p.note,
            }
            for p in view["proposals"]
        ],
        "not_billable": [
            {
                "id": x.id,
                "start": x.start.astimezone(tz).strftime("%H:%M"),
                "end": x.end.astimezone(tz).strftime("%H:%M"),
                "reason": x.note,
            }
            for x in view["excluded"]
        ],
        "proposals_waiting": len(view["proposals"]),
        "unassigned_folders": list(view["unassigned"]),
        # Settle these with the user before entering the day (mark_entered refuses otherwise).
        "possible": [
            {
                "id": p["id"],
                "start": p["start"].astimezone(tz).strftime("%H:%M"),
                "end": p["end"].astimezone(tz).strftime("%H:%M"),
                "minutes": round(p["minutes"]),
                "project": p["project"],
                "ticket": p["tracker_id"],
                "prompts": p["prompts"],
                # Replies kept finishing this long after the last prompt (#79): was anyone
                # there? Kept, it bills; dropped, it doesn't.
                "unattended": bool(p.get("unattended")),
                # To decide from: the last activity before, the first after, and how long it
                # was quiet. Look up what was asked around those times in the session's log.
                "last_activity_before": p["before"].astimezone(tz).strftime("%H:%M")
                if p.get("before")
                else None,
                "first_activity_after": p["after"].astimezone(tz).strftime("%H:%M")
                if p.get("after")
                else None,
                "quiet_minutes": p.get("quiet_minutes"),
            }
            for p in view["possible"]
        ],
        "without_ticket": [
            {
                "start": r["start"].astimezone(tz).strftime("%H:%M"),
                "end": r["end"].astimezone(tz).strftime("%H:%M"),
                "minutes": round(r["minutes"]),
                "project": r["project"],
                "branch": r.get("branch"),
            }
            for r in view["rows"]
            if not r["tracker_id"] and not r.get("note")
        ],
        "to_settle": to_settle(view),
        # Not blocking: long stretches of the working day with nothing recorded, to ask about.
        "gaps": [
            {"start": a.astimezone(tz).strftime("%H:%M"), "end": b.astimezone(tz).strftime("%H:%M")}
            for a, b in _gaps(view)
        ],
    }


def _gaps(view: dict) -> list[tuple[datetime, datetime]]:
    """Gaps longer than possible_gap_minutes between the first and last time of the day that
    no row, possible time or proposal covers."""
    limit = timedelta(minutes=settings().possible_gap_minutes or 60)
    spans = sorted(
        [(r["start"], r["end"]) for r in view["rows"]]
        + [(p["start"], p["end"]) for p in view["possible"]]
        + [(t.start, t.end) for t in view["proposals"]]
    )
    out, edge = [], None
    for a, b in spans:
        if edge is not None and a - edge > limit:
            out.append((edge, a))
        edge = b if edge is None else max(edge, b)
    return out


def last_activity(db: Session, project_id: int):
    """When the project last had session activity or hand-entered time, or None."""
    events = db.scalar(
        select(func.max(ActivityEvent.at)).where(ActivityEvent.project_id == project_id)
    )
    entries = db.scalar(select(func.max(TimeEntry.end)).where(TimeEntry.project_id == project_id))
    known = [x for x in (events, entries) if x is not None]
    return max(known) if known else None


def _week_clients(db: Session, client: str | None) -> list[str | None]:
    """The clients a week is made of, each with its own tracker: itself and its sub-clients, or
    every client for ALL."""
    if client == ALL:
        return sorted({p.client or NO_CLIENT for p in projects(db)}) or [None]
    return [client, *(sub_clients(db, client) if client else [])]


def _week_own(db: Session, client: str | None, monday: date) -> dict:
    """One client's own week, without its sub-clients."""
    days, totals = [], {}
    untracked: dict[str, list[str]] = {}
    unassigned: dict[str, int] = {}
    for i in range(7):
        v = day_own(db, client, monday + timedelta(days=i))
        days.append(
            {
                "day": v["day"],
                # An entered day counts what's in the tracker; Ledger's own is beside it.
                "minutes": v["entered"]["minutes"]
                if v["entered"] and not v["entered"]["changed"]
                else v["minutes"],
                "ledger_minutes": v["minutes"],
                "entered": v["entered"],
                "proposals": len(v["proposals"]),
            }
        )
        for k, mins in v["totals"]:
            totals[k] = totals.get(k, 0) + mins
        for folder, n in v["unassigned"].items():
            unassigned[folder] = unassigned.get(folder, 0) + n
        for p, notes in v["untracked"].items():
            for n in notes.split(", "):
                if n not in untracked.setdefault(p, []):
                    untracked[p].append(n)
    return {
        "client": client or NO_CLIENT,
        "tracker": _tracker(db, client),
        "days": days,
        "minutes": sum(d["minutes"] for d in days),
        "ledger_minutes": sum(d["ledger_minutes"] for d in days),
        "totals": totals,
        "untracked": untracked,
        "unassigned": unassigned,
    }


UNENTERED_MAX = 92
_UNENTERED: dict[tuple, tuple[float, list[dict]]] = {}
_UNENTERED_TTL = 60.0


def unentered(db: Session, client: str | None, today: date | None = None) -> list[dict]:
    """Days with time that aren't in the client's time tracker yet, or that changed since they
    were entered, from `unentered_days` back to yesterday, for each client with a tracker (every
    client for ALL; a client and the clients that are part of it):
    `[{client, day, minutes, changed}]`, oldest first. Today is left out (it isn't over). Off
    (empty) while `unentered_days` is 0.

    It's on every page (the number beside Today), so it's kept for a minute, and found again at
    once when a day is entered or kept as entered, time is added or removed, or activity arrives
    for those days. Only days with activity or time and no entry, and days entered from Ledger's
    rows, are worked out in full."""
    import time

    n = min(settings().unentered_days, UNENTERED_MAX)
    if n <= 0:
        return []
    tz = _tz()
    today = today or datetime.now(tz).date()
    first = today - timedelta(days=n)
    start, end = day_bounds(first)[0], day_bounds(today)[0]
    clients = [c for c in _week_clients(db, client) if c and _tracker(db, c)["name"]]
    if not clients:
        return []
    key = (
        client,
        today,
        n,
        tuple(clients),
        db.execute(select(func.count(EnteredDay.id), func.max(EnteredDay.entered_at))).one(),
        db.scalar(
            select(func.max(ActivityEvent.id)).where(
                ActivityEvent.at >= start, ActivityEvent.at < end
            )
        ),
        db.execute(select(func.count(TimeEntry.id), func.max(TimeEntry.id))).one(),
    )
    now = time.monotonic()
    hit = _UNENTERED.get(key)
    if hit and now - hit[0] < _UNENTERED_TTL:
        return hit[1]
    out = []
    for c in clients:
        ids = [p.id for p in _mine(db, c)]
        if not ids:
            continue
        at = [
            *db.scalars(
                select(ActivityEvent.at).where(
                    ActivityEvent.project_id.in_(ids),
                    ActivityEvent.at >= start,
                    ActivityEvent.at < end,
                )
            ),
            *db.scalars(
                select(TimeEntry.start).where(
                    TimeEntry.project_id.in_(ids),
                    TimeEntry.excluded.is_(False),
                    TimeEntry.start >= start,
                    TimeEntry.start < end,
                )
            ),
        ]
        days = {(a if a.tzinfo else a.replace(tzinfo=UTC)).astimezone(tz).date() for a in at}
        entered = dict(
            db.execute(
                select(EnteredDay.day, EnteredDay.from_tracker).where(
                    EnteredDay.client == c, EnteredDay.day >= first, EnteredDay.day < today
                )
            ).all()
        )
        for d in sorted(x for x in days - entered.keys() if first <= x < today):
            minutes = day_own(db, c, d)["minutes"]
            if minutes:
                out.append({"client": c, "day": d, "minutes": minutes, "changed": False})
        # An entered day whose work changed since (a late import, time corrected or removed)
        # stays listed too, until it's entered again or kept as entered (#106). A day copied
        # from the tracker is what the tracker says, so it never shows as changed.
        for d in sorted(x for x, copied in entered.items() if not copied):
            v = day_own(db, c, d)
            if v["entered"] and v["entered"]["changed"]:
                out.append({"client": c, "day": d, "minutes": v["minutes"], "changed": True})
    out.sort(key=lambda x: (x["day"], x["client"]))
    if len(_UNENTERED) > 64:
        _UNENTERED.clear()
    _UNENTERED[key] = (now, out)
    return out


def week(db: Session, client: str | None, any_day: date) -> dict:
    """Monday to Sunday: each day's total, whether it's been entered, and totals per ticket.
    Several clients together (ALL, or a client with sub-clients) are exactly the sum of each
    client's own week, in `clients`: a day entered into a client's tracker counts as it's there."""
    monday = any_day - timedelta(days=any_day.weekday())
    own = [_week_own(db, c, monday) for c in _week_clients(db, client)]
    one = own[0] if len(own) == 1 and client != ALL else None
    days = [
        {
            "day": parts[0]["day"],
            "minutes": sum(d["minutes"] for d in parts),
            "ledger_minutes": sum(d["ledger_minutes"] for d in parts),
            "entered": parts[0]["entered"] if one else None,
            "proposals": sum(d["proposals"] for d in parts),
        }
        for parts in zip(*(w["days"] for w in own), strict=True)
    ]
    totals: dict[tuple, float] = {}
    for w in own:
        for k, mins in w["totals"].items():
            totals[k] = totals.get(k, 0) + mins
    return {
        "monday": monday,
        "tracker": one["tracker"] if one else None,
        "days": days,
        "minutes": sum(d["minutes"] for d in days),
        "ledger_minutes": sum(d["ledger_minutes"] for d in days),
        "totals": sorted(totals.items(), key=lambda kv: -kv[1]),
        "untracked": {p: ", ".join(n) for w in own for p, n in w["untracked"].items()},
        "unassigned": own[0]["unassigned"],  # the same for every client: folders of no project
        "by_client": sorted(
            ((w["client"], w["minutes"]) for w in own if w["minutes"]), key=lambda kv: -kv[1]
        ),
        "clients": own,
    }
