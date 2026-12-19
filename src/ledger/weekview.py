"""The Week page: everything done in a week, by client and project. Hours, AI usage, and each
ticket with where it stood, its latest update and its time."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import service, timetrack, tokenuse, work
from .models import Handoff

#: Tickets shown per project before the rest fold into one line.
SHOWN = 6


def _tickets(db: Session, project_ids: list[int], monday: date) -> dict[tuple[int, str], dict]:
    """Each ticket as it stood at the end of the week: its state, whether it moved or was
    finished that week, and the week's latest update line."""
    start = timetrack.day_bounds(monday)[0]
    end = timetrack.day_bounds(monday + timedelta(days=6))[1]
    out: dict[tuple[int, str], dict] = {}
    for h in db.scalars(
        select(Handoff)
        .where(Handoff.project_id.in_(project_ids or [0]), Handoff.created_at < end)
        .order_by(Handoff.created_at, Handoff.id)
    ):
        t = out.setdefault(
            (h.project_id, h.tracker_id),
            {"state": None, "moved": False, "finished": False, "latest": None},
        )
        if h.created_at >= start:
            t["moved"] = True
            # Finished is reaching done this week: not a note on one that was done before.
            t["finished"] = h.state == "done" and (t["finished"] or t["state"] != "done")
            t["latest"] = h.update_line or t["latest"]
        t["state"] = h.state
    return out


def _usage(rows: list[dict]) -> dict:
    return {k: sum(r[k] for r in rows) for k in ("replies", "api_usd", "share_usd")}


def _project(p, name, own, stood, titles, usage) -> dict | None:
    """One project's week, or None when nothing happened in it."""
    hours = {tid: m for (proj, tid), m in own["totals"].items() if proj == name}
    mine = {tid: t for (pid, tid), t in stood.items() if p and pid == p.id}
    ids = {tid for tid in hours if tid} | {tid for tid, t in mine.items() if t["moved"]}
    if not hours and not ids and not usage:
        return None
    tickets = [
        {
            "state": None,
            "moved": False,
            "finished": False,
            "latest": None,
            **mine.get(tid, {}),
            "tracker_id": tid,
            "title": titles.get((p.id, tid)) if p else None,
            "minutes": hours.get(tid, 0),
        }
        for tid in ids
    ]
    tickets.sort(key=lambda t: (not t["finished"], -t["minutes"], t["tracker_id"]))
    return {
        "project": name,
        "client": own["client"],
        "minutes": sum(hours.values()),
        "usage": _usage(usage),
        "tickets": tickets[:SHOWN],
        "folded": tickets[SHOWN:],
        "folded_minutes": sum(t["minutes"] for t in tickets[SHOWN:]),
        # Only said where the project has tickets: elsewhere it's simply the project's time.
        "no_ticket_minutes": hours.get(None, 0) if tickets else 0,
        "no_ticket": ", ".join(own["untracked"].get(name, [])),
    }


def build(db: Session, client: str | None, any_day: date) -> dict:
    """The week `any_day` is in, for a client (its sub-clients inside its card) or for ALL (a
    card per client). Project and ticket hours are Ledger's record; a day entered into a tracker
    counts in the totals as it is there, so `ledger_minutes` goes beside a total that differs."""
    w = timetrack.week(db, client, any_day)
    monday, sunday = w["monday"], w["monday"] + timedelta(days=6)
    projects = {p.name: p for p in timetrack.mine(db, client)}
    ids = [p.id for p in projects.values()]
    stood = _tickets(db, ids, monday)
    titles = work.titles(db, ids)
    use = tokenuse.summary(db, client, monday, sunday)
    by_project = {x["project"]: x for x in use["projects"] if x["matched"]}

    own = {c["client"]: c for c in w["clients"]}
    inside: dict[str, list[str]] = {}
    for name in own:
        parent = next(
            (c for c in own if c.lower() == (service.parent_of(db, name) or "").lower()), None
        )
        inside.setdefault(parent or name, []).append(name)

    cards = []
    for top, members in inside.items():
        rows = []
        for member in sorted(members, key=lambda m: (m != top, m)):
            names = {n for n, p in projects.items() if (p.client or timetrack.NO_CLIENT) == member}
            names |= {proj for proj, _tid in own[member]["totals"]}
            for name in names:
                used = [by_project[name]] if name in by_project else []
                row = _project(projects.get(name), name, own[member], stood, titles, used)
                if row:
                    rows.append(row)
        if not rows and not any(own[m]["minutes"] for m in members):
            continue
        rows.sort(key=lambda r: (-r["minutes"], -r["usage"]["api_usd"], r["project"]))
        cards.append(
            {
                "client": top,
                "subs": [m for m in members if m != top],
                "minutes": sum(own[m]["minutes"] for m in members),
                "ledger_minutes": sum(own[m]["ledger_minutes"] for m in members),
                "usage": _usage([r["usage"] for r in rows]),
                "projects": rows,
                "trackers": [t for m in members if (t := _entered(own[m]))],
            }
        )
    cards.sort(key=lambda c: (-c["minutes"], -c["usage"]["api_usd"], c["client"]))

    moved = [t for t in stood.values() if t["moved"]]
    finished = sum(t["finished"] for t in moved)
    today = datetime.now(timetrack._tz()).date()
    return {
        "monday": monday,
        "sunday": sunday,
        "prev": monday - timedelta(days=7),
        "next": monday + timedelta(days=7),
        "days": w["days"],
        "minutes": w["minutes"],
        "ledger_minutes": w["ledger_minutes"],
        "finished": finished,
        "others_moved": len(moved) - finished,
        "usage": use["total"],
        "subscription": use["subscription"],
        "unpriced": use["unpriced"],
        # A month's fee is split over the whole month's use, so this month's shares still move.
        "share_moves": monday <= today and sunday >= today.replace(day=1),
        "cards": cards,
        "unmatched": _unmatched(w, use) if client == timetrack.ALL else [],
    }


def _entered(own: dict) -> dict | None:
    """Which of a client's days with time are in its tracker, aren't, or changed since."""
    name = own["tracker"]["name"]
    if not name:
        return None
    out: dict = {"name": name, "client": own["client"], "in": [], "changed": [], "missing": []}
    for d in own["days"]:
        if d["entered"]:
            out["changed" if d["entered"]["changed"] else "in"].append(d["day"])
        elif d["minutes"]:
            out["missing"].append(d["day"])
    return out if out["in"] or out["changed"] or out["missing"] else None


def _unmatched(w: dict, use: dict) -> list[dict]:
    """Folders with activity or AI usage that belong to no project yet."""
    out = {folder: {"folder": folder, "usage": _usage([])} for folder in w["unassigned"]}
    for x in use["projects"]:
        if not x["matched"]:
            folder = x["project"].removeprefix("not matched: ")
            out[folder] = {"folder": folder, "usage": _usage([x])}
    return sorted(out.values(), key=lambda x: (-x["usage"]["api_usd"], x["folder"]))
