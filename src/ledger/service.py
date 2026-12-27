"""Shared reads and writes: projects, the write cap, the write log, and the text checks.

Who may change what is enforced here. Sessions (MCP) can record where tickets stand and set a
project's next step; adding projects and changing their client, folders, priority, status and
rules is the owner's, through the CLI or the board.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from functools import lru_cache

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import settings
from .models import Meta, Project, WriteLog
from .rules import sensitive

#: Writes from these sources are sessions, never the owner.
AGENT_SOURCES = {"claude-code", "codex", "mcp"}
OWNER_ONLY_FIELDS = {"status", "priority", "rules", "client", "dirs"}
STATUSES = ("active", "parked")
#: Projects without a client, together: how pages and days name them.
NO_CLIENT = "No client"


class WriteRefused(Exception):
    pass


# ---- text ---------------------------------------------------------------------------------


@lru_cache(maxsize=8)
def _extra_patterns(items: tuple[tuple[str, str], ...]) -> tuple[tuple[str, re.Pattern], ...]:
    return tuple((label, re.compile(rx)) for label, rx in items)


def check_text(field: str, text: str | None, *, limit: int | None = None) -> None:
    """Refuse text that looks like a secret (naming the rule, never the text) or is too long."""
    extra = _extra_patterns(tuple(sorted(settings().sensitive_patterns.items())))
    rule = sensitive(text, extra)
    if rule:
        raise WriteRefused(f"{field} looks like it contains {rule}; nothing was saved.")
    if limit and text and len(text) > limit:
        raise WriteRefused(f"{field} is {len(text)} characters; the limit is {limit}.")


def tracker_id(value: str | None, *, required: bool = True) -> str | None:
    tid = (value or "").strip().upper()
    if not tid:
        if required:
            raise WriteRefused("tracker_id must be a ticket like ABC-123.")
        return None
    if not re.match(settings().tracker_id_pattern, tid):
        raise WriteRefused("tracker_id must be a ticket like ABC-123.")
    return tid


def state(value: str) -> str:
    s = " ".join((value or "").split()).lower()
    for known in settings().task_states:
        if known.lower() == s:
            return known  # as listed: "waiting on PR"
    raise WriteRefused(f"state must be one of: {', '.join(settings().task_states)}.")


def free_text(kind: str, what: str) -> None:
    if not settings().free_text(kind):
        raise WriteRefused(
            f"This instance keeps references only: {what} can't be recorded "
            f"(add {kind!r} to free_text_allowed to allow it)."
        )


# ---- projects -----------------------------------------------------------------------------


def projects(db: Session, *, include_archived: bool = False) -> list[Project]:
    """Projects in priority order; an archived client's projects only when asked for (#12)."""
    rows = list(db.scalars(select(Project).order_by(Project.priority, Project.name)))
    if include_archived:
        return rows
    gone = archived_clients(db)
    return [p for p in rows if (p.client or "").lower() not in gone]


def find(db: Session, name: str) -> Project:
    """Any project by name, an archived client's included: reading is always allowed."""
    key = (name or "").strip().lower()
    p = db.scalar(select(Project).where(func.lower(Project.name) == key)) if key else None
    if p is None:
        raise LookupError(f"No project named {name!r}.")
    return p


def writable(db: Session, name: str) -> Project:
    """A project that may be changed: not one of an archived client's."""
    p = find(db, name)
    if p.client and p.client.lower() in archived_clients(db):
        raise WriteRefused(
            f"{p.name} belongs to {p.client}, which is archived: unarchive the client to change "
            "its projects."
        )
    return p


# ---- archived clients (#12) -----------------------------------------------------------------

ARCHIVED_KEY = "archived_clients"


def archived_clients(db: Session) -> set[str]:
    """Clients you've stopped working for, lower-cased."""
    import json

    row = db.get(Meta, ARCHIVED_KEY)
    return {c.lower() for c in json.loads(row.value)} if row else set()


def archived_client_names(db: Session) -> list[str]:
    """Archived clients as spelled on their projects."""
    gone = archived_clients(db)
    return sorted(
        {
            p.client
            for p in projects(db, include_archived=True)
            if p.client and p.client.lower() in gone
        }
    )


def _set_archived(db: Session, names: set[str]) -> None:
    import json

    row = db.get(Meta, ARCHIVED_KEY)
    value = json.dumps(sorted(names))
    if row is None:
        db.add(Meta(key=ARCHIVED_KEY, value=value))
    else:
        row.value = value


# ---- sub-clients and standup days (#29) ------------------------------------------------------

PARENTS_KEY = "client_parents"  # {sub-client, lower-cased: parent as spelled}
STANDUP_DAYS_KEY = "standup_days"  # {client, lower-cased: ["mon", ...]}
WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def meta_value(db: Session, key: str) -> str | None:
    """A stored setting's text, read once per page read (#105)."""
    from .kept import kept

    return kept(("meta", key), lambda: row.value if (row := db.get(Meta, key)) else None)


def _meta_json(db: Session, key: str) -> dict:
    import json

    value = meta_value(db, key)
    return json.loads(value) if value else {}


def _set_meta_json(db: Session, key: str, value: dict) -> None:
    import json

    row = db.get(Meta, key)
    text = json.dumps(value, sort_keys=True)
    if row is None:
        db.add(Meta(key=key, value=text))
    else:
        row.value = text


def _spelled(db: Session, client: str) -> str:
    """The client's name as spelled on its projects; refused if no project has it."""
    name = next(
        (
            p.client
            for p in projects(db, include_archived=True)
            if p.client and p.client.lower() == client.strip().lower()
        ),
        None,
    )
    if name is None:
        raise WriteRefused(f"No client named {client!r}.")
    return name


def parent_of(db: Session, client: str | None) -> str | None:
    """The client this one is part of, if any."""
    return _meta_json(db, PARENTS_KEY).get((client or "").lower())


def sub_clients(db: Session, client: str | None) -> list[str]:
    """Clients that are part of this one, as spelled on their projects."""
    want = (client or "").lower()
    subs = {c for c, parent in _meta_json(db, PARENTS_KEY).items() if parent.lower() == want}
    return sorted(
        {p.client for p in projects(db, include_archived=True) if (p.client or "").lower() in subs}
    )


def set_parent(db: Session, client: str, parent: str | None, *, source: str) -> str:
    """Make a client part of another (its time counts in the parent's views too), or, with no
    parent, on its own again. One level: a parent can't itself be part of another."""
    name = _spelled(db, client)
    parents = _meta_json(db, PARENTS_KEY)
    if parent:
        parent = _spelled(db, parent)
        if parent.lower() == name.lower():
            raise WriteRefused("A client can't be part of itself.")
        if parent.lower() in parents:
            raise WriteRefused(f"{parent} is itself part of {parents[parent.lower()]}.")
        if sub_clients(db, name):
            raise WriteRefused(f"{name} has clients of its own, so it can't be part of another.")
        parents[name.lower()] = parent
    else:
        parents.pop(name.lower(), None)
    check_cap(db, source)
    _set_meta_json(db, PARENTS_KEY, parents)
    log(db, source, "client parent", None, f"{name}: {parent or 'on its own'}")
    db.commit()
    return name


def standup_schedule(db: Session, client: str | None) -> dict:
    """A client's standup cadence: {"days": weekday numbers (0 is Monday), "every": 1 for every
    week or 2 for every other week, "start": the first meeting a two-week cadence counts from,
    "own": whether it was set for this client (else `standup_weekdays`, every week), "time": when
    the meeting starts, HH:MM}."""
    from datetime import date

    from .config import settings

    raw = _meta_json(db, STANDUP_DAYS_KEY).get((client or "").lower())
    if raw is None:
        return {
            "days": settings().weekday_numbers(),
            "every": 1,
            "start": None,
            "own": False,
            "time": settings().standup_cutoff,
        }
    if isinstance(raw, list):  # the first form: days only
        raw = {"days": raw}
    start = raw.get("start")
    return {
        "days": {WEEKDAYS.index(d) for d in raw.get("days", [])},
        "every": int(raw.get("every") or 1),
        "start": date.fromisoformat(start) if start else None,
        "own": True,
        "time": raw.get("time") or settings().standup_cutoff,
    }


def standup_weekdays(db: Session, client: str | None) -> set[int]:
    """The weekdays a client has a standup on (0 is Monday)."""
    return standup_schedule(db, client)["days"]


def set_standup_days(
    db: Session,
    client: str,
    days: list[str] | None,
    *,
    source: str,
    every: int = 1,
    start=None,
    time: str | None = None,
) -> str:
    """A client's standup days (["mon"], or [] for none), every week or every other week
    (`every`=2, counted from the meeting on `start`), or None for the instance default.
    `time` (HH:MM): when the meeting starts; the day's draft is kept as its notes then (default
    `standup_cutoff`)."""
    name = _spelled(db, client)
    table = _meta_json(db, STANDUP_DAYS_KEY)
    if days is None:
        table.pop(name.lower(), None)
    else:
        clean = []
        for d in days:
            d = d.strip().lower()[:3]
            if d not in WEEKDAYS:
                raise WriteRefused(f"Not a weekday: {d!r}. Use mon, tue, … sun.")
            if d not in clean:
                clean.append(d)
        if every not in (1, 2):
            raise WriteRefused("Standups are every week (1) or every other week (2).")
        entry: dict = {"days": sorted(clean, key=WEEKDAYS.index), "every": every}
        if time:
            entry["time"] = _hhmm(time)
        if every == 2:
            if start is None:
                raise WriteRefused("Every other week needs the date of one meeting to count from.")
            if WEEKDAYS[start.weekday()] not in clean:
                raise WriteRefused(f"{start} isn't one of the standup days.")
            entry["start"] = start.isoformat()
        table[name.lower()] = entry
    check_cap(db, source)
    _set_meta_json(db, STANDUP_DAYS_KEY, table)
    detail = "default" if days is None else f"{days} every {every} week(s)"
    if time:
        detail += f" at {_hhmm(time)}"
    log(db, source, "standup days", None, f"{name}: {detail}")
    db.commit()
    return name


def _hhmm(text: str) -> str:
    """A meeting time as HH:MM (24-hour), or refused."""
    import re as _re

    m = _re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", text or "")
    if not m or int(m[1]) > 23 or int(m[2]) > 59:
        raise WriteRefused("The meeting time reads HH:MM, e.g. 09:00.")
    return f"{int(m[1]):02d}:{m[2]}"


PEOPLE_KEY = "client_people"
MAX_PEOPLE = 40


def _people_raw(db: Session, client: str | None) -> dict:
    raw = _meta_json(db, PEOPLE_KEY).get((client or "").lower()) or {}
    listed = raw.get("people") or []
    if isinstance(listed, dict):  # the first form: {role: name}
        listed = [
            {"id": i, "role": r, "name": n, "handles": {}, "status": "confirmed"}
            for i, (r, n) in enumerate(listed.items(), 1)
        ]
    return {
        "show": bool(raw.get("show")),
        "sessions": bool(raw.get("sessions")),
        "people": listed,
    }


def people(db: Session, client: str | None) -> dict:
    """A client's optional people list: {"show": names next to roles in the notes, "sessions":
    sessions see the list (to tell who's who on GitHub, the tracker…) and may suggest people,
    "people": [{id, role, name, handles: {service: handle}, status: confirmed | pending}]}.
    Empty and off unless the user keeps one."""
    return _people_raw(db, client)


def people_shown(db: Session, client: str | None) -> dict[str, str]:
    """Role -> name to show next to roles right now ({} when off or empty)."""
    p = people(db, client)
    if not p["show"]:
        return {}
    return {x["role"]: x["name"] for x in p["people"] if x["status"] == "confirmed" and x["name"]}


def people_for_sessions(db: Session, client: str | None) -> list[dict] | None:
    """What a session may see: confirmed people with their handles, and suggestions waiting for
    the user. None when the client hasn't turned this on."""
    p = people(db, client)
    if not p["sessions"]:
        return None
    return [
        {
            **{k: x[k] for k in ("id", "role", "name", "handles", "status")},
            "note": x.get("note", ""),
            "projects": x.get("projects", []),
        }
        for x in p["people"]
    ]


def _handles(parts: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in parts:
        svc, sep, handle = part.partition(":")
        svc, handle = " ".join(svc.split()).lower(), handle.strip()
        if not sep or not svc or not handle:
            raise WriteRefused(f"A handle reads service: handle, e.g. github: sam-k ({part!r}).")
        check_text("service", svc, limit=30)
        check_text("handle", handle, limit=80)
        out[svc] = handle
    return out


def _save_people(
    db: Session, name: str, show: bool, sessions: bool, listed: list, *, source: str
) -> None:
    if len(listed) > MAX_PEOPLE:
        raise WriteRefused(f"At most {MAX_PEOPLE} people per client.")
    table = _meta_json(db, PEOPLE_KEY)
    if listed or show or sessions:
        table[name.lower()] = {"show": show, "sessions": sessions, "people": listed}
    else:
        table.pop(name.lower(), None)
    check_cap(db, source)
    _set_meta_json(db, PEOPLE_KEY, table)


def set_people(
    db: Session, client: str, text: str, show: bool, *, sessions: bool = False, source: str
) -> str:
    """The user's people list for a client, one per line: "role = name | github: sam-k |
    linear: sam@example.com" (name and handles optional past the role; blank to clear), with
    whether names show next to roles and whether sessions see the list. Suggestions waiting
    for the user's OK are kept."""
    name = _spelled(db, client)
    listed: list[dict] = []
    for line in (text or "").splitlines():
        if not line.strip():
            continue
        head, *rest = line.split("|")
        role, sep, person = head.partition("=")
        role, person = " ".join(role.split()), " ".join(person.split())
        if not sep or not role:
            raise WriteRefused(f"Each line reads role = name | service: handle: {line.strip()!r}.")
        check_text("role", role, limit=60)
        if person:
            check_text("name", person, limit=60)
        extra = {"note": "", "projects": []}
        handle_parts = []
        for part in rest:
            key = part.partition(":")[0].strip().lower()
            if key == "note":
                extra["note"] = " ".join(part.partition(":")[2].split())
                check_text("note", extra["note"], limit=140)
            elif key == "projects":
                extra["projects"] = [
                    " ".join(x.split()) for x in part.partition(":")[2].split(",") if x.strip()
                ]
            else:
                handle_parts.append(part)
        listed.append(
            {
                "role": role,
                "name": person,
                "handles": _handles(handle_parts),
                "status": "confirmed",
                **extra,
            }
        )
    waiting = [x for x in people(db, name)["people"] if x["status"] == "pending"]
    listed += waiting
    for i, x in enumerate(listed, 1):
        x["id"] = i
    _save_people(db, name, bool(show), bool(sessions), listed, source=source)
    log(
        db,
        source,
        "people",
        None,
        f"{name}: {len(listed)} people, names {'on' if show else 'off'}, "
        f"sessions {'on' if sessions else 'off'}",
    )
    db.commit()
    return name


def propose_person(
    db: Session,
    client: str,
    role: str,
    name: str = "",
    handles: dict | None = None,
    *,
    source: str,
    note: str = "",
) -> int:
    """A session's suggestion for the client's people list (a role, a name, handles it saw), to
    be confirmed by the user. Refused unless the client lets sessions see the list."""
    cname = _spelled(db, client)
    p = people(db, cname)
    if not p["sessions"]:
        raise WriteRefused(f"{cname} doesn't share its people list with sessions.")
    role, name = " ".join((role or "").split()), " ".join((name or "").split())
    if not role:
        raise WriteRefused("Say the person's role.")
    check_text("role", role, limit=60)
    if name:
        check_text("name", name, limit=60)
    clean = _handles([f"{k}: {v}" for k, v in (handles or {}).items()])
    note = " ".join((note or "").split())
    if note:
        check_text("note", note, limit=140)
    listed = p["people"]
    new_id = max((x["id"] for x in listed), default=0) + 1
    listed.append(
        {
            "id": new_id,
            "role": role,
            "name": name,
            "handles": clean,
            "status": "pending",
            "note": note,
            "projects": [],
        }
    )
    _save_people(db, cname, p["show"], p["sessions"], listed, source=source)
    log(db, source, "people suggested", None, f"{cname}: {role}")
    return new_id


def confirm_person(db: Session, client: str, person_id: int, keep: bool, *, source: str) -> str:
    """The user's answer to a suggestion: kept (merged into that role's entry: the name, and
    handles added) or dropped."""
    cname = _spelled(db, client)
    p = people(db, cname)
    listed = p["people"]
    x = next((x for x in listed if x["id"] == int(person_id)), None)
    if x is None or x["status"] != "pending":
        raise WriteRefused(f"No suggestion {person_id} waiting for {cname}.")
    listed.remove(x)
    if keep:
        same = next(
            (
                y
                for y in listed
                if y["status"] == "confirmed" and y["role"].lower() == x["role"].lower()
            ),
            None,
        )
        if same:
            same["name"] = x["name"] or same["name"]
            same["handles"] = {**same["handles"], **x["handles"]}
            same["note"] = x.get("note") or same.get("note", "")
        else:
            listed.append({**x, "status": "confirmed"})
    _save_people(db, cname, p["show"], p["sessions"], listed, source=source)
    log(db, source, "people " + ("confirmed" if keep else "dropped"), None, f"{cname}: {x['role']}")
    return "kept" if keep else "dropped"


NO_BRANCH_TICKETS_KEY = "no_branch_tickets"


def branch_tickets(db: Session, client: str | None) -> bool:
    """Whether a ticket in a branch name (feature/abc-42-…) counts as a ticket for this client.
    On unless switched off: a client that doesn't work in tickets (your own company, say) gets
    plain project time, whatever its branches are called."""
    import json

    row = db.get(Meta, NO_BRANCH_TICKETS_KEY)
    off = {c.lower() for c in json.loads(row.value)} if row else set()
    return (client or "").lower() not in off


def set_branch_tickets(db: Session, client: str, on: bool, *, source: str) -> tuple[str, int]:
    """Switch tickets from branch names on or off for a client. Switching off also clears the
    tickets its past activity got from branch names (the branch itself was never kept, so
    switching back on applies from then on). Returns the client's name and events changed."""
    import json

    from .models import ActivityEvent

    name = next(
        (
            p.client
            for p in projects(db, include_archived=True)
            if p.client and p.client.lower() == client.strip().lower()
        ),
        None,
    )
    if name is None:
        raise WriteRefused(f"No client named {client!r}.")
    check_cap(db, source)
    row = db.get(Meta, NO_BRANCH_TICKETS_KEY)
    off = set(json.loads(row.value)) if row else set()
    off = {c for c in off if c.lower() != name.lower()} | (set() if on else {name})
    value = json.dumps(sorted(off))
    if row is None:
        db.add(Meta(key=NO_BRANCH_TICKETS_KEY, value=value))
    else:
        row.value = value
    changed = 0
    if not on:
        ids = [p.id for p in projects(db, include_archived=True) if (p.client or "") == name]
        for e in db.scalars(
            select(ActivityEvent).where(
                ActivityEvent.project_id.in_(ids or [0]), ActivityEvent.tracker_id.is_not(None)
            )
        ):
            e.tracker_id, e.branch_label = None, "another branch"
            changed += 1
    log(db, source, "branch tickets", None, f"{'on' if on else 'off'}: {name}")
    db.commit()
    return name, changed


def archive_client(db: Session, client: str, *, source: str) -> str:
    """The client leaves the client picker, Today and Time; its projects become read-only; its
    history stays under Past clients. Returns the client's name as spelled on its projects."""
    name = next(
        (p.client for p in projects(db) if p.client and p.client.lower() == client.strip().lower()),
        None,
    )
    if name is None:
        raise WriteRefused(f"No active client named {client!r}.")
    check_cap(db, source)
    _set_archived(db, archived_clients(db) | {name.lower()})
    log(db, source, "archive", None, name)
    return name


def unarchive_client(db: Session, client: str, *, source: str) -> str:
    gone = archived_clients(db)
    if client.strip().lower() not in gone:
        raise WriteRefused(f"{client!r} isn't archived.")
    name = next(c for c in archived_client_names(db) if c.lower() == client.strip().lower())
    check_cap(db, source)
    _set_archived(db, gone - {client.strip().lower()})
    log(db, source, "unarchive", None, name)
    return name


def client_name(db: Session, client: str) -> str:
    """The client as the owner spelled it on the projects."""
    for p in projects(db):
        if (p.client or "").lower() == (client or "").strip().lower():
            return p.client
    raise LookupError(f"No projects for client {client!r}.")


def time_client(db: Session, client: str) -> str:
    """A client whose time is asked about, as client_name gives it; projects without a client
    are NO_CLIENT, asked for by that name or left empty, as their Time page and days go by."""
    if (client or "").strip().lower() in ("", NO_CLIENT.lower()) and any(
        not p.client for p in projects(db)
    ):
        return NO_CLIENT
    return client_name(db, client)


def spelled_as(db: Session, client: str | None, *, besides: int | None = None) -> str | None:
    """A client name as given to a project, spelled as the other projects already spell it, so a
    capital doesn't split one client in two (#108). A new client keeps the given spelling."""
    client = " ".join((client or "").split())
    if not client:
        return None
    for p in projects(db, include_archived=True):
        if p.id != besides and p.client and p.client.lower() == client.lower():
            return p.client
    return client


def rename_client(db: Session, old: str, new: str, *, source: str) -> tuple[str, str]:
    """Rename a client, or settle its spelling: its projects and everything kept under its name
    (entered days, standup notes, session updates, its tracker and rounding, people, standup
    days, the update reminder, its parent link and its own sub-clients' links, archived and
    branch-ticket settings) move to the new name together. Every spelling of the old name
    moves, so `rename acme Acme` joins a client split by a capital. Returns (old, new) as
    spelled. Refused if the new name is another client's, or if two spellings each have a row
    for the same day (say, a day entered under both): nothing changes then."""
    import json

    from sqlalchemy import update

    from . import tracker as _tr
    from .models import EnteredDay, SessionUpdate, StandupNote

    check_cap(db, source)
    name = _spelled(db, old)
    new = " ".join((new or "").split())
    if not new or new.lower() == NO_CLIENT.lower():
        raise WriteRefused("Give the client's new name.")
    check_text("client", new, limit=100)
    a, b = name.lower(), new.lower()
    every = projects(db, include_archived=True)
    if a != b and any(p.client and p.client.lower() == b for p in every):
        raise WriteRefused(f"{new} is already a client: rename to a name no client has.")
    clashes = []
    for model, cols in (
        (EnteredDay, ("day",)),
        (StandupNote, ("day",)),
        (SessionUpdate, ("session_id", "day")),
    ):
        keys = [
            tuple(getattr(r, c) for c in cols)
            for r in db.scalars(select(model).where(func.lower(model.client).in_({a, b})))
        ]
        twice = sorted(k for k in set(keys) if keys.count(k) > 1)
        clashes += [f"{model.__tablename__} {k[-1]}" for k in twice]
    if clashes:
        raise WriteRefused(
            "Both spellings have a row for: " + ", ".join(clashes) + ". Remove one of each first."
        )
    for model in (Project, EnteredDay, StandupNote, SessionUpdate):
        db.execute(
            update(model)
            .where(func.lower(model.client) == a)
            .values(client=new)
            .execution_options(synchronize_session="fetch")
        )
    if a != b:
        row = db.get(Meta, _tr._key(name))
        if row is not None:
            if (stale := db.get(Meta, _tr._key(new))) is not None:
                db.delete(stale)
                db.flush()
            row.key = _tr._key(new)
        from .sessions import REMINDER_KEY

        for key in (STANDUP_DAYS_KEY, PEOPLE_KEY, REMINDER_KEY):
            table = _meta_json(db, key)
            if a in table:
                table[b] = table.pop(a)
                _set_meta_json(db, key, table)
        for key in (ARCHIVED_KEY, NO_BRANCH_TICKETS_KEY):
            row = db.get(Meta, key)
            if row is not None:
                names = json.loads(row.value)
                row.value = json.dumps(sorted(new if c.lower() == a else c for c in names))
    parents = _meta_json(db, PARENTS_KEY)
    if a in parents:
        parents[b] = parents.pop(a)
    parents = {k: (new if v.lower() == a else v) for k, v in parents.items()}
    _set_meta_json(db, PARENTS_KEY, parents)
    log(db, source, "rename client", None, f"{name} -> {new}")
    return name, new


def add_project(
    db: Session,
    name: str,
    *,
    client: str | None = None,
    dirs: list[str] | None = None,
    priority: int = 3,
    next_step: str | None = None,
    source: str = "cli",
) -> Project:
    """A project exists because the owner added it. Nothing reads a code host."""
    if source in AGENT_SOURCES:
        raise WriteRefused("Only the owner adds projects.")
    name = (name or "").strip()
    if not name or "/" in name:
        raise WriteRefused("A project here is a name, not owner/repo.")
    for field, text in (("name", name), ("client", client), ("next_step", next_step)):
        if text:
            check_text(field, text, limit=settings().next_step_max if field == "next_step" else 100)
    for d in dirs or []:
        check_text("dirs", d, limit=200)
    if not 1 <= int(priority) <= 5:
        raise WriteRefused("Priority is 1 (highest) to 5.")
    if db.scalar(select(Project.id).where(func.lower(Project.name) == name.lower())):
        raise WriteRefused(f"{name} is already a project.")
    p = Project(
        name=name,
        client=spelled_as(db, client),
        dirs=[d.strip() for d in dirs or [] if d.strip()] or None,
        priority=int(priority),
        status="active",
        next_step=(next_step or "").strip() or None,
        next_step_set_at=datetime.now(UTC) if next_step else None,
    )
    db.add(p)
    db.flush()
    claim_folders(db, p)
    log(db, source, "add", name, f"client={p.client} dirs={p.dirs}")
    return p


def claim_folders(db: Session, p: Project) -> int:
    """Activity (and tokens) already recorded in this project's folders, that matched no project
    then (the project didn't exist yet, or didn't list the folder), moves to it."""
    from sqlalchemy import update

    from .models import ActivityEvent

    if not p.dirs:
        return 0
    from .tokenuse import claim

    r = db.execute(
        update(ActivityEvent)
        .where(ActivityEvent.project_id.is_(None), ActivityEvent.dir.in_(p.dirs))
        .values(project_id=p.id)
    )
    claim(db, list(p.dirs), p.id)  # their tokens move with them
    return r.rowcount or 0


def update_project(db: Session, name: str, *, source: str, **fields) -> Project:
    check_cap(db, source)
    p = writable(db, name)
    bad = set(fields) - ({"next_step"} | OWNER_ONLY_FIELDS)
    if bad:
        raise WriteRefused(f"Unknown field(s): {', '.join(sorted(bad))}.")
    if source in AGENT_SOURCES and set(fields) & OWNER_ONLY_FIELDS:
        raise WriteRefused(
            "Sessions can set the next step and record handoffs; client, folders, status, "
            "priority and rules are the owner's to change."
        )
    if "status" in fields and fields["status"] not in STATUSES:
        raise WriteRefused(f"Status must be one of: {', '.join(STATUSES)}.")
    if "priority" in fields and not 1 <= int(fields["priority"]) <= 5:
        raise WriteRefused("Priority is 1 (highest) to 5.")
    for k, v in fields.items():
        for text in v if isinstance(v, list) else [v]:
            if isinstance(text, str):
                check_text(k, text, limit=settings().next_step_max if k == "next_step" else None)
    if "client" in fields:
        fields["client"] = spelled_as(db, fields["client"], besides=p.id)
    for k, v in fields.items():
        setattr(p, k, v)
    if fields.get("dirs"):
        claim_folders(db, p)
    if "next_step" in fields:
        p.next_step_set_at = datetime.now(UTC)
    log(db, source, "update", p.name, ", ".join(sorted(fields)))
    return p


# ---- the write cap and log ------------------------------------------------------------------


#: Who isn't a session: the user, on the board or the command line, and the demo data.
NOT_SESSIONS = ("board", "cli", "demo")


def check_cap(db: Session, source: str) -> None:
    """The hourly limit on what sessions write. The user's own clicks and commands aren't
    limited, and don't use up the sessions' share."""
    if source.split(":")[0] in NOT_SESSIONS:
        return
    since = datetime.now(UTC) - timedelta(hours=1)
    n = db.scalar(
        select(func.count())
        .select_from(WriteLog)
        .where(
            WriteLog.at >= since,
            *(WriteLog.source != who for who in NOT_SESSIONS),
            *(WriteLog.source.not_like(f"{who}:%") for who in NOT_SESSIONS),
        )
    )
    cap = settings().writes_per_hour
    if n >= cap:
        raise WriteRefused(f"Write cap reached ({cap}/hour). Try later.")


def log(db: Session, source: str, action: str, project: str | None, detail: str) -> None:
    db.add(WriteLog(source=source[:50], action=action, project=project, detail=detail[:2000]))
