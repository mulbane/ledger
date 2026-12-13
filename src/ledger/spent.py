"""Time spent on a project, over its whole life: tracked time month by month, and, before
tracking began, estimates from commit history, always kept apart and labelled as estimates."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from . import service, timetrack
from .config import settings
from .models import ActivityEvent, Estimate, Project, TimeEntry
from .rules import work_from_commits


def tracking_began(db: Session, p: Project) -> datetime | None:
    """The first activity or time entry Ledger has for the project."""
    firsts = [
        db.scalar(select(func.min(ActivityEvent.at)).where(ActivityEvent.project_id == p.id)),
        db.scalar(select(func.min(TimeEntry.start)).where(TimeEntry.project_id == p.id)),
    ]
    firsts = [f if f.tzinfo else f.replace(tzinfo=UTC) for f in firsts if f]
    return min(firsts) if firsts else None


def estimate_from_git(
    db: Session,
    project: str,
    commits: list[datetime],
    *,
    before: datetime | None = None,
    gap_minutes: int = 120,
    lead_minutes: int = 30,
) -> dict:
    """Replace the project's git estimates with stretches built from these commit times, only
    before tracking began (or `before`), so nothing is counted twice."""
    p = service.writable(db, project)
    cutoff = before or tracking_began(db, p) or datetime.now(UTC)
    times = [t if t.tzinfo else t.replace(tzinfo=UTC) for t in commits]
    stretches = work_from_commits(
        [t for t in times if t < cutoff],
        gap=timedelta(minutes=gap_minutes),
        lead=timedelta(minutes=lead_minutes),
    )
    db.execute(delete(Estimate).where(Estimate.project_id == p.id, Estimate.source == "git"))
    minutes = 0.0
    for start, end, n in stretches:
        end = min(end, cutoff)
        if end <= start:
            continue
        db.add(Estimate(project_id=p.id, source="git", start=start, end=end, commits=n))
        minutes += (end - start).total_seconds() / 60
    db.commit()
    return {
        "project": p.name,
        "before": cutoff,
        "commits": sum(1 for t in times if t < cutoff),
        "stretches": len(stretches),
        "hours": round(minutes / 60, 1),
    }


def clear_estimates(db: Session, project: str) -> int:
    p = service.writable(db, project)
    n = db.execute(delete(Estimate).where(Estimate.project_id == p.id)).rowcount
    db.commit()
    return n


def summary(db: Session, project: str, today: date | None = None) -> dict:
    """Tracked (billed) and estimated hours by month, newest first, with totals and the first
    and last day worked."""
    p = service.find(db, project)
    tz = ZoneInfo(settings().timezone)
    today = today or datetime.now(tz).date()
    months: dict[str, dict] = {}
    worked: list[date] = []

    def month(d: date) -> dict:
        key = d.strftime("%Y-%m")
        return months.setdefault(
            key, {"month": key, "label": d.strftime("%b %Y"), "tracked": 0.0, "estimated": 0.0}
        )

    began = tracking_began(db, p)
    if began:
        d = began.astimezone(tz).date()
        client = p.client or timetrack.NO_CLIENT
        while d <= today:
            minutes = sum(
                r["minutes"]
                for r in timetrack.day_own(db, client, d)["rows"]
                if r["project_id"] == p.id
            )
            if minutes:
                month(d)["tracked"] += minutes
                worked.append(d)
            d += timedelta(days=1)
    for e in db.scalars(select(Estimate).where(Estimate.project_id == p.id)):
        start = e.start if e.start.tzinfo else e.start.replace(tzinfo=UTC)
        end = e.end if e.end.tzinfo else e.end.replace(tzinfo=UTC)
        d = start.astimezone(tz).date()
        month(d)["estimated"] += (end - start).total_seconds() / 60
        worked.append(d)
    rows = [
        {**m, "tracked": round(m["tracked"] / 60, 1), "estimated": round(m["estimated"] / 60, 1)}
        for m in sorted(months.values(), key=lambda m: m["month"], reverse=True)
    ]
    return {
        "project": p.name,
        "months": rows,
        "tracked": round(sum(m["tracked"] for m in rows), 1),
        "estimated": round(sum(m["estimated"] for m in rows), 1),
        "first": min(worked) if worked else None,
        "last": max(worked) if worked else None,
        "tracking_began": began.astimezone(tz).date() if began else None,
    }
