"""`ledger seed-demo`: made-up companies, projects, tickets and time, for screenshots and trying
Ledger out. Every name here is invented."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import service, timetrack, work
from .config import settings
from .models import Project

SOURCE = "demo"

PROJECTS = [
    # name, client, dirs, priority, next step
    ("billing-api", "Acme Robotics", ["billing-api"], 1, "Open the PR for the new invoice API"),
    ("mobile-app", "Acme Robotics", ["mobile-app"], 2, "Test offline mode on a slow network"),
    ("data-pipeline", "Globex", ["data-pipeline", "etl-jobs"], 1, "Re-run the nightly export"),
]

TICKETS = {
    # project: [(ticket, title, [(days ago, hour, state), ...])]
    "billing-api": [
        (
            "ACME-42",
            "Migrate billing to the new API and retire the old client",
            [(4, 10, "started"), (3, 11, "in progress"), (1, 16, "in review")],
        ),
        ("ACME-43", "Add retries to webhook delivery", [(2, 9, "started"), (1, 10, "in progress")]),
        ("ACME-51", "Fix rounding on invoice totals", [(3, 14, "todo"), (1, 15, "blocked")]),
        ("ACME-38", "Remove the legacy pricing table", [(4, 9, "in progress"), (2, 17, "done")]),
        ("ACME-55", "Export invoices as CSV for finance", [(1, 17, "todo")]),
    ],
    "mobile-app": [
        (
            "MOB-7",
            "Cache the order list for offline use",
            [(3, 10, "started"), (1, 11, "in progress")],
        ),
        ("MOB-9", "Push notifications for shipped orders", [(2, 13, "todo")]),
    ],
    "data-pipeline": [
        ("GLX-101", "Nightly export to the data warehouse", [(2, 9, "started"), (1, 9, "done")]),
        ("GLX-104", "Deduplicate customer records", [(1, 14, "in progress")]),
        ("GLX-110", "Alert when a load job runs long", [(1, 16, "todo")]),
    ],
}


class NotEmpty(Exception):
    pass


def _working_days_back(today: date, n: int) -> date:
    d = today
    while n > 0:
        d -= timedelta(days=1)
        if d.weekday() < 5:
            n -= 1
    return d


def seed(db: Session, *, force: bool = False) -> str:
    if not force and db.scalar(select(func.count(Project.id))):
        raise NotEmpty("This database already has projects; pass --force to add the demo anyway.")
    s = settings()
    cap = s.writes_per_hour
    s.writes_per_hour = 10**9  # the demo writes far more than an hour's cap
    try:
        return _seed(db)
    finally:
        s.writes_per_hour = cap


def _seed(db: Session) -> str:
    tz = ZoneInfo(settings().timezone)
    now = datetime.now(tz)
    today = now.date()

    def at(days_back: int, hour: int, minute: int = 0) -> datetime:
        d = _working_days_back(today, days_back) if days_back else today
        t = datetime.combine(d, datetime.min.time(), tzinfo=tz).replace(hour=hour, minute=minute)
        return min(t, now - timedelta(minutes=1))

    for name, client, dirs, prio, nxt in PROJECTS:
        service.add_project(
            db, name, client=client, dirs=dirs, priority=prio, next_step=nxt, source=SOURCE
        )
    db.flush()
    n_handoffs = 0
    for project, tix in TICKETS.items():
        for tid, title, steps in tix:
            for i, (days_back, hour, state) in enumerate(steps):
                work.record(
                    db,
                    project,
                    tracker_id=tid,
                    state=state,
                    source=SOURCE,
                    title=title if i == 0 else "",
                    at=at(days_back, hour),
                )
                n_handoffs += 1
    db.flush()

    work.record_decision(
        db,
        "billing-api",
        tracker_id="ACME-42",
        text="Keep the old client behind a flag for one release",
        source=SOURCE,
    )
    work.record_decision(
        db,
        "data-pipeline",
        tracker_id="GLX-104",
        text="Match customers on email and postcode, not name",
        source=SOURCE,
    )
    work.record_question(
        db,
        "billing-api",
        text="Should rounding follow the customer's currency or always two decimals?",
        tracker_id="ACME-51",
        ask="finance lead",
        source=SOURCE,
    )
    work.record_question(
        db,
        "mobile-app",
        text="How long may cached orders be shown before they must refresh?",
        tracker_id="MOB-7",
        ask="product owner",
        source=SOURCE,
    )
    work.record_question(
        db,
        "data-pipeline",
        text="Which warehouse schema should the export write to after the migration?",
        ask="data team",
        source=SOURCE,
    )

    # A question that's been answered: it stays on the project page with its answer.
    q = work.record_question(
        db,
        "billing-api",
        text="Can the old client stay behind a flag for one release?",
        tracker_id="ACME-42",
        ask="tech lead",
        source=SOURCE,
    )
    db.flush()
    work.answer_question(db, q.id, answer="Yes, for one release only.", source=SOURCE)

    # Activity: a few days of prompts and replies in each project's folder.
    sessions = [
        # (days back, project folder, branch, [(start hour, minute, minutes of work)])
        (2, "billing-api", "feature/acme-43-webhook-retries", [(9, 5, 70), (13, 30, 55)]),
        (2, "data-pipeline", "fix/glx-101-nightly-export", [(15, 0, 90)]),
        (1, "billing-api", "feature/acme-42-new-billing-api", [(9, 10, 150), (14, 0, 75)]),
        (1, "mobile-app", "feature/mob-7-offline-orders", [(11, 30, 40)]),
        (1, "data-pipeline", "feature/glx-104-dedupe", [(16, 0, 60)]),
        (0, "billing-api", "feature/acme-43-webhook-retries", [(8, 40, 50), (10, 0, 35)]),
        (0, "mobile-app", "feature/mob-7-offline-orders", [(11, 0, 25)]),
        (1, "scratch-notes", "main", [(17, 30, 10)]),
        # An evening on `dev`, with no ticket in the branch: "No ticket · on dev".
        (1, "billing-api", "dev", [(18, 0, 40)]),
    ]
    n_events = 0
    for k, (days_back, folder, branch, spans) in enumerate(sessions):
        for j, (hour, minute, length) in enumerate(spans):
            start = at(days_back, hour, minute)
            sid = f"demo-{k}-{j}"
            t = start
            while t < start + timedelta(minutes=length):
                for kind, when in (("prompt", t), ("stop", t + timedelta(minutes=4))):
                    if when.astimezone(UTC) < datetime.now(UTC):
                        timetrack.record(
                            db,
                            dir=folder,
                            branch=branch,
                            session_id=sid,
                            event=kind,
                            at=when,
                            source="import",
                            capped=False,
                        )
                        n_events += 1
                t += timedelta(minutes=9)
    # Quick questions with long gaps while reviewing (each answered within a minute): little of
    # it is counted, so it shows as possible time to keep or drop.
    for hour, minute in [(15, 35), (16, 0), (16, 24), (16, 47)]:
        t = at(1, hour, minute)
        for kind, when in (("prompt", t), ("stop", t + timedelta(seconds=50))):
            if when.astimezone(UTC) < datetime.now(UTC):
                timetrack.record(
                    db,
                    dir="billing-api",
                    branch="fix/acme-51-invoice-rounding",
                    session_id="demo-review",
                    event=kind,
                    at=when,
                    source="import",
                    capped=False,
                )
                n_events += 1
    db.flush()

    # A meeting entered by hand, a proposal waiting, and a stretch that isn't billable.
    yday = _working_days_back(today, 1)
    base = datetime.combine(yday, datetime.min.time(), tzinfo=tz)
    timetrack.add_entry(
        db,
        "billing-api",
        base.replace(hour=12, minute=30),
        base.replace(hour=13),
        note="Planning call",
    )
    timetrack.propose(
        db,
        "mobile-app",
        base.replace(hour=17),
        base.replace(hour=17, minute=30),
        "MOB-9",
        "Design review",
    )
    timetrack.exclude(
        db, "Globex", base.replace(hour=15, minute=40), base.replace(hour=16), "Laptop update"
    )

    # Last working day's approved notes, for both clients.
    work.save_standup(
        db,
        "Acme Robotics",
        yday,
        yesterday="ACME-38, Remove the legacy pricing table: done.\nACME-43: started.",
        today="ACME-42: keep going on the new billing API.\nMOB-7: offline cache.",
        blockers="None.",
        wins="ACME-38 shipped a day early.",
        details="The pricing table had no reads in 30 days before removal.",
        source=SOURCE,
    )
    work.save_standup(
        db,
        "Globex",
        yday,
        yesterday="GLX-101, Nightly export: started.",
        today="GLX-101: finish the export.",
        blockers="None.",
        source=SOURCE,
    )
    # A user to open the board with. Only ever made by seeding: never use it for real data.
    from . import users

    demo_user = ""
    if users.find(db, "demo") is None:
        users.create(db, "demo", "demo", strict=False)
        demo_user = " and a sign-in user demo / demo"
    return (
        f"seeded {len(PROJECTS)} projects for 2 made-up clients, {n_handoffs} handoffs, "
        f"{n_events} activity events, 2 decisions, 3 questions and 2 standups{demo_user}"
    )
