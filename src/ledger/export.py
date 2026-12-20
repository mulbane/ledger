"""Getting your data out: time as CSV (what's billed, as the Time page shows it) and everything as
JSON. Nothing secret is exported: no password or token hashes, no instance secrets."""

from __future__ import annotations

import csv
import io
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, inspect, select
from sqlalchemy.orm import Session

from . import __version__, service, timetrack, work
from .config import settings
from .models import (
    ActivityEvent,
    Change,
    Decision,
    EnteredDay,
    Estimate,
    Handoff,
    Project,
    Question,
    SessionUpdate,
    StandupNote,
    Ticket,
    TimeEntry,
    TokenUse,
)

MAX_DAYS = 366
TIME_COLUMNS = [
    "date",
    "start",
    "end",
    "minutes",
    "hours",
    "client",
    "project",
    "ticket",
    "title",
    "note",
    "kind",
    "entered",
]
#: Tables in the JSON export, parents first. Users, API tokens, the write log and Ledger's own
#: values (session secret, board-set sign-in settings) are left out on purpose.
TABLES = [
    Project,
    Ticket,
    Handoff,
    Decision,
    Question,
    Change,
    StandupNote,
    SessionUpdate,
    TimeEntry,
    Estimate,
    EnteredDay,
    ActivityEvent,
    TokenUse,
]


def _days(start: date, end: date) -> list[date]:
    if end < start:
        raise service.WriteRefused("The end date is before the start date.")
    if (end - start).days >= MAX_DAYS:
        raise service.WriteRefused(f"At most {MAX_DAYS} days at a time.")
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def time_rows(
    db: Session, client: str | None, start: date, end: date, project: str | None = None
) -> list[dict]:
    """Billed time, one row per stretch, in local time; every client unless one is named. With
    `project`: only that project's, plus its estimates from commit history, marked as such."""
    tz = ZoneInfo(settings().timezone)
    clients = sorted(
        {p.client or timetrack.NO_CLIENT for p in service.projects(db, include_archived=True)}
    )
    only = None
    if project:
        only = service.find(db, project)
        clients = [only.client or timetrack.NO_CLIENT]
    elif client == timetrack.ALL:  # the same clients as the pages: archived ones left out
        clients = sorted({p.client or timetrack.NO_CLIENT for p in service.projects(db)})
    elif client:
        named = [c for c in clients if c.lower() == client.lower()]
        clients = named + (service.sub_clients(db, named[0]) if named else [])
    titles = work.titles(db, [p.id for p in service.projects(db, include_archived=True)])
    out = []
    for d in _days(start, end):
        for c in clients:
            v = timetrack.day_own(db, c, d)
            entered = bool(v["entered"]) and not v["entered"]["changed"]
            for r in v["rows"]:
                if only and r["project_id"] != only.id:
                    continue
                out.append(
                    {
                        "date": d.isoformat(),
                        "start": r["start"].astimezone(tz).strftime("%H:%M"),
                        "end": r["end"].astimezone(tz).strftime("%H:%M"),
                        "minutes": round(r["minutes"]),
                        "hours": f"{r['minutes'] / 60:.2f}",
                        "client": c,
                        "project": r["project"],
                        "ticket": r["tracker_id"] or "",
                        "title": titles.get((r["project_id"], r["tracker_id"])) or "",
                        "note": r.get("note") or "",
                        "kind": "by hand" if r["kind"] == "entry" else "sessions",
                        "entered": "yes" if entered else "",
                    }
                )
    if only:
        lo = datetime.combine(start, datetime.min.time(), tzinfo=tz)
        hi = datetime.combine(end + timedelta(days=1), datetime.min.time(), tzinfo=tz)
        for x in db.scalars(
            select(Estimate)
            .where(Estimate.project_id == only.id, Estimate.start >= lo, Estimate.start < hi)
            .order_by(Estimate.start)
        ):
            s_, e_ = (t if t.tzinfo else t.replace(tzinfo=UTC) for t in (x.start, x.end))
            minutes = (e_ - s_).total_seconds() / 60
            out.append(
                {
                    "date": s_.astimezone(tz).date().isoformat(),
                    "start": s_.astimezone(tz).strftime("%H:%M"),
                    "end": e_.astimezone(tz).strftime("%H:%M"),
                    "minutes": round(minutes),
                    "hours": f"{minutes / 60:.2f}",
                    "client": clients[0],
                    "project": only.name,
                    "ticket": "",
                    "title": "",
                    "note": f"{x.commits} commit{'s' if x.commits != 1 else ''}",
                    "kind": f"estimated from {x.source}",
                    "entered": "",
                }
            )
        out.sort(key=lambda r: (r["date"], r["start"]))
    return out


def time_csv(
    db: Session, client: str | None, start: date, end: date, project: str | None = None
) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=TIME_COLUMNS, lineterminator="\n")
    w.writeheader()
    w.writerows(time_rows(db, client, start, end, project))
    return buf.getvalue()


def _value(v):
    if isinstance(v, datetime):
        return (v if v.tzinfo else v.replace(tzinfo=UTC)).astimezone(UTC).isoformat()
    if isinstance(v, date):
        return v.isoformat()
    return v


def everything(db: Session, client: str | None = None) -> dict:
    """Every record, table by table, as stored (times in UTC); only one client's with `client`
    (an archived one included)."""
    ids = None
    if client:
        ids = {
            p.id
            for p in service.projects(db, include_archived=True)
            if (p.client or "").lower() == client.strip().lower()
        }
    data = {}
    for model in TABLES:
        cols = [c.key for c in inspect(model).column_attrs]
        q = select(model).order_by(*inspect(model).primary_key)
        if ids is not None:
            if model is Project:
                q = q.where(Project.id.in_(ids or [0]))
            elif "project_id" in cols:
                q = q.where(model.project_id.in_(ids or [0]))
            elif model in (StandupNote, SessionUpdate, EnteredDay):
                q = q.where(func.lower(model.client) == client.strip().lower())
        rows = db.scalars(q).all()
        data[model.__tablename__] = [{c: _value(getattr(r, c)) for c in cols} for r in rows]
    return {
        "ledger_version": __version__,
        "exported_at": datetime.now(UTC).isoformat(),
        "timezone": settings().timezone,
        "client": client,
        "tables": data,
    }


TOKEN_COLUMNS = [
    "client",
    "project",
    "model",
    "replies",
    "input",
    "cache_write_5m",
    "cache_write_1h",
    "cache_read",
    "output",
    "api_usd",
    "subscription_share_usd",
]


def tokens_csv(db: Session, client: str | None, start: date, end: date) -> str:
    """Tokens per project and model for a range of days: the counts, the cost at API prices and
    the share of the subscription (blank when none is set)."""
    from sqlalchemy import select as sel

    from . import tokenuse
    from .timetrack import _tz, day_bounds, mine

    t = tokenuse.summary(db, client, start, end)  # checks the range, and the months' totals
    lo, hi = day_bounds(start)[0], day_bounds(end)[1]
    ids = {p.id: p for p in mine(db, client)}
    table, plans, tz = tokenuse.prices(db), tokenuse.subscription(db), _tz()
    rows: dict = {}
    for r in db.scalars(sel(TokenUse).where(TokenUse.at >= lo, TokenUse.at < hi)):
        p = ids.get(r.project_id)
        if client != timetrack.ALL and p is None:
            continue
        key = (p.client if p else "", p.name if p else f"not matched: {r.dir}", r.model)
        x = rows.setdefault(
            key,
            {
                **dict.fromkeys(tokenuse.COUNTS, 0),
                "replies": 0,
                "api": 0.0,
                "share": 0.0,
                "priced": True,
            },
        )
        for k in tokenuse.COUNTS:
            x[k] += getattr(r, k)
        x["replies"] += 1
        c = tokenuse.cost(r, table)
        if c is None:
            x["priced"] = False
            continue
        x["api"] += c
        month = r.at.astimezone(tz).strftime("%Y-%m")
        fee, total = tokenuse.fee_for(plans, month), t["months"][month]["api_usd"]
        if fee is not None and total > 0:
            x["share"] += fee * c / total
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(TOKEN_COLUMNS)
    for (cl, proj, model), x in sorted(rows.items()):
        w.writerow(
            [
                cl,
                proj,
                model,
                x["replies"],
                *(x[k] for k in tokenuse.COUNTS),
                f"{x['api']:.2f}" if x["priced"] else "",
                f"{x['share']:.2f}" if plans and x["priced"] else "",
            ]
        )
    return out.getvalue()
