"""`ledger seed-demo`: made-up companies, projects, tickets and time, for screenshots and trying
Ledger out. Every name here is invented."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import service, sessions, timetrack, work
from .config import settings
from .models import Project

SOURCE = "demo"

PROJECTS = [
    # name, client, dirs, priority, next step
    ("billing-api", "Acme Robotics", ["billing-api"], 1, "Open the PR for the new invoice API"),
    ("mobile-app", "Acme Robotics", ["mobile-app"], 2, "Test offline mode on a slow network"),
    ("data-pipeline", "Globex", ["data-pipeline", "etl-jobs"], 1, "Re-run the nightly export"),
    # Your own company, which doesn't work in tickets, and a product that grew inside it.
    ("initech-site", "Initech", ["initech-site"], 2, "Write the pricing page copy"),
    ("labs-app", "Initech Labs", ["labs-app"], 1, "Ship the signup flow to the beta group"),
]

#: What each ticket's latest handoff says changed, for the Week page and standups.
UPDATES = {
    "ACME-38": "Removed it after 30 days with no reads.",
    "ACME-42": "Approved, then changed after review: the tech lead has to approve it again.",
    "ACME-43": "Failed deliveries now retry five times. Tests are next.",
    "ACME-51": "Waiting on whether rounding follows the customer's currency.",
    "ACME-57": "Ready; it goes up as soon as the billing API PR merges.",
    "MOB-7": "Orders open offline. How long to keep them is still open.",
    "GLX-101": "The export runs end to end every night.",
    "GLX-104": "Customers now match on email and postcode.",
}

TICKETS = {
    # project: [(ticket, title, [(days ago, hour, state), ...])]
    "billing-api": [
        (
            "ACME-42",
            "Migrate billing to the new API and retire the old client",
            [
                (4, 10, "started"),
                (3, 11, "in progress"),
                (2, 16, "in review"),
                (1, 15, "needs re-approval"),
            ],
        ),
        (
            "ACME-57",
            "Show tax lines on invoices",
            [(2, 11, "in progress"), (1, 12, "waiting on PR")],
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


#: What a blocked ticket waits on, given on its latest handoff (#73).
BLOCKERS = {
    "ACME-51": {
        "waiting_on": "the finance lead",
        "unblocks_when": "The finance lead picks the customer's currency or two decimals.",
        "meanwhile": "Webhook retries (ACME-43).",
        "ask": "Can finance decide by Friday?",
    },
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
    cap, allowed = s.writes_per_hour, s.free_text_allowed
    s.writes_per_hour = 10**9  # the demo writes far more than an hour's cap
    s.free_text_allowed = [*allowed, "blockers"]  # the made-up blocker says what unblocks it
    try:
        return _seed(db)
    finally:
        s.writes_per_hour, s.free_text_allowed = cap, allowed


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
                last = i == len(steps) - 1
                blocker = BLOCKERS.get(tid, {}) if last and state == "blocked" else {}
                if blocker:
                    blocker = {**blocker, "since": at(days_back + 1, 14).isoformat()}
                work.record(
                    db,
                    project,
                    tracker_id=tid,
                    state=state,
                    source=SOURCE,
                    title=title if i == 0 else "",
                    update=UPDATES.get(tid, "") if last else "",
                    at=at(days_back, hour),
                    **blocker,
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
    worked = [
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
    for k, (days_back, folder, branch, spans) in enumerate(worked):
        for j, (hour, minute, length) in enumerate(spans):
            start = at(days_back, hour, minute)
            sid = f"demo-{k}-{j}"
            t = start
            while t < start + timedelta(minutes=length):
                # On ACME-42's branch, the first half hour's prompts were about ACME-57 (#78).
                named = (
                    ["ACME-57"]
                    if branch.startswith("feature/acme-42") and t < start + timedelta(minutes=30)
                    else None
                )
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
                            tickets=named if kind == "prompt" else None,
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
    # One prompt in the evening, then replies that kept finishing for over an hour with no new
    # one (a long task left running): with unattended_minutes set, it waits to be kept (#79).
    t = at(1, 19)
    replies = [("stop", t + timedelta(minutes=m)) for m in range(6, 71, 8)]
    for kind, when in [("prompt", t), *replies]:
        if when.astimezone(UTC) < datetime.now(UTC):
            timetrack.record(
                db,
                dir="billing-api",
                branch="feature/acme-43-webhook-retries",
                session_id="demo-unattended",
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

    # Where each client's time goes, and how it rounds. Acme's is entered by hand from the Time
    # page; Globex has a session do it. Initech doesn't bill time anywhere.
    from . import tracker

    tracker.save(
        db,
        "Acme Robotics",
        name="Harvest",
        where="Acme workspace",
        projects={"billing-api": "Billing platform", "mobile-app": "Mobile"},
        round_minutes=15,
        round_mode="nearest",
        entry="hand",
    )
    tracker.save(
        db,
        "Globex",
        name="Globex timesheet",
        round_minutes=6,
        round_mode="nearest",
        entry="session",
    )
    service.set_branch_tickets(db, "Initech", False, source=SOURCE)
    service.set_branch_tickets(db, "Initech Labs", False, source=SOURCE)
    service.set_parent(db, "Initech Labs", "Initech", source=SOURCE)
    service.set_standup_days(db, "Initech", [], source=SOURCE)
    service.set_standup_days(db, "Initech Labs", ["mon"], source=SOURCE)
    for days_back, folder, branch, spans in [
        (1, "labs-app", "feature/signup-2", [(10, 0, 80)]),
        (2, "labs-app", "main", [(14, 0, 60)]),
        (2, "initech-site", "redesign", [(9, 30, 45)]),
        (3, "initech-site", "main", [(11, 0, 35)]),
    ]:
        for j, (hour, minute, length) in enumerate(spans):
            start = at(days_back, hour, minute)
            t = start
            while t < start + timedelta(minutes=length):
                for kind, when in (("prompt", t), ("stop", t + timedelta(minutes=4))):
                    timetrack.record(
                        db,
                        dir=folder,
                        branch=branch,
                        session_id=f"demo-i-{folder}-{days_back}-{j}",
                        event=kind,
                        at=when,
                        source="import",
                        capped=False,
                    )
                    n_events += 1
                t += timedelta(minutes=9)

    # A day already in Harvest (entered before Ledger knew): copied from it as it is there. What
    # Harvest has comes first; Ledger's own record stays as evidence, and the quick review
    # prompts nobody billed are kept, folded away, as not billed.
    day3 = _working_days_back(today, 3)
    b3 = datetime.combine(day3, datetime.min.time(), tzinfo=tz)
    for hour, minute, length in [(9, 0, 95), (13, 0, 60)]:
        t = b3.replace(hour=hour, minute=minute)
        while t < b3.replace(hour=hour, minute=minute) + timedelta(minutes=length):
            for kind, when in (("prompt", t), ("stop", t + timedelta(minutes=4))):
                timetrack.record(
                    db,
                    dir="billing-api",
                    branch="feature/acme-42-new-billing-api",
                    session_id=f"demo-h-{hour}",
                    event=kind,
                    at=when,
                    source="import",
                    capped=False,
                )
                n_events += 1
            t += timedelta(minutes=9)
    for hour, minute in [(16, 0), (16, 25), (16, 52)]:
        t = b3.replace(hour=hour, minute=minute)
        for kind, when in (("prompt", t), ("stop", t + timedelta(seconds=50))):
            timetrack.record(
                db,
                dir="billing-api",
                branch="fix/acme-51-invoice-rounding",
                session_id="demo-h-review",
                event=kind,
                at=when,
                source="import",
                capped=False,
            )
            n_events += 1
    db.flush()
    timetrack.mark_entered(
        db,
        "Acme Robotics",
        day3,
        source=SOURCE,
        entries=[
            {
                "start": b3.replace(hour=9).isoformat(),
                "end": b3.replace(hour=10, minute=42).isoformat(),
                "project": "Billing platform",
                "description": "ACME-42 Migrate billing to the new API",
            },
            {
                "start": b3.replace(hour=10, minute=45).isoformat(),
                "end": b3.replace(hour=11, minute=15).isoformat(),
                "project": "Billing platform",
                "description": "Sprint planning",
            },
            {
                "start": b3.replace(hour=13).isoformat(),
                "end": b3.replace(hour=14, minute=5).isoformat(),
                "project": "Billing platform",
                "description": "ACME-42 Migrate billing to the new API",
            },
        ],
    )

    # Globex's day two back, entered by a session, then a call added afterwards: it shows as
    # changed since entered, says which rows aren't as they went in, and can be kept (#91).
    day2 = _working_days_back(today, 2)
    b2 = datetime.combine(day2, datetime.min.time(), tzinfo=tz)
    timetrack.mark_entered(db, "Globex", day2, source=SOURCE, settled=True)
    db.flush()
    timetrack.add_entry(
        db,
        "data-pipeline",
        b2.replace(hour=16, minute=30),
        b2.replace(hour=17),
        tracker_id="GLX-101",
        note="Export review call",
    )

    # Work from before Ledger was tracking it, estimated from commit times (never billed).
    from . import spent

    began = spent.tracking_began(db, service.find(db, "billing-api"))
    commits = []
    for week in range(3, 9):
        for day_, hours in ((1, (10, 11, 15)), (3, (9, 14)), (4, (16,))):
            d = (
                today
                - timedelta(weeks=week)
                - timedelta(days=today.weekday())
                + timedelta(days=day_)
            )
            for h in hours:
                commits.append(datetime.combine(d, datetime.min.time(), tzinfo=tz).replace(hour=h))
    spent.estimate_from_git(db, "billing-api", commits, before=began)

    # Last working day's approved notes, for both clients.
    # Written the way a session writes them: what the day was about, then notes for questions.
    # People are named by role; Acme's people list adds the names on the board.
    acme = work.draft(db, "Acme Robotics", yday)
    work.save_standup(
        db,
        "Acme Robotics",
        yday,
        yesterday=(
            "**Most of yesterday went to moving billing to the new API.** The new client is in "
            "review behind a flag the tech lead agreed to keep for one release. I also finished "
            "removing the legacy pricing table, a day early."
        ),
        today=(
            "**Get the billing API PR merged, then start webhook retries.** If there's time, the "
            "offline order cache."
        ),
        # Blockers and notes for questions as Ledger groups them (#73): by where work stands.
        blockers=acme["blockers"],
        details=acme["details"],
        source=SOURCE,
    )
    work.save_standup(
        db,
        "Globex",
        yday,
        yesterday=(
            "**Most of yesterday went to the nightly export to the warehouse.** It runs end to "
            "end; the data team still has to say which schema it writes to."
        ),
        today="**Finish deduplicating customer records.**",
        blockers="None.",
        details=(
            "GLX-101 Nightly export to the data warehouse: done.\n"
            "GLX-104 Deduplicate customer records: in progress. The data team picks the schema."
        ),
        source=SOURCE,
    )
    # Acme keeps a people list (made up), shown next to roles and shared with sessions; one
    # person a session suggested waits for the user's OK. Globex has none: roles only.
    service.set_people(
        db,
        "Acme Robotics",
        "\n".join(
            [
                "finance lead = Dana Whitfield | slack: @dana | linear: dana@acme.example"
                " | note: owns invoicing and the rounding rules",
                "tech lead = Marco Ruiz | github: mruiz | slack: @marco"
                " | note: approves billing API changes",
                "product owner = Aisha Bello | slack: @aisha | note: decides mobile scope",
            ]
        ),
        True,
        sessions=True,
        source=SOURCE,
    )
    service.propose_person(
        db,
        "Acme Robotics",
        "payments reviewer",
        "Jun Park",
        {"github": "jpark-acme"},
        source=SOURCE,
        note="reviews webhook and payment changes",
    )
    # What one session did, saved to paste into a chat: yesterday's and today's.
    for kind, what, affects, waits_on in (
        (
            "production",
            "Dropped the legacy pricing table.",
            "Nobody: it had no reads in 30 days.",
            "",
        ),
        ("ready", "The switch to the new billing API, behind its flag.", "", "tech lead"),
    ):
        sessions.record_change(
            db,
            "billing-api",
            kind=kind,
            text=what,
            affects=affects,
            waits_on=waits_on,
            tracker_id="ACME-38" if kind == "production" else "ACME-42",
            session_id="demo-evening",
            source=SOURCE,
        )
    for day_, title, parts in (
        (
            yday,
            "Billing update: the new API client is in review",
            {
                "done": "ACME-42: billing now talks to the new API through one client, so the "
                "old one can go (billing-api, PR #128).\n"
                "ACME-38: removed the legacy pricing table a day early (billing-api, PR #126).",
                "production": "Dropped the legacy pricing table. It had no reads in 30 days, so "
                "nobody should notice.",
                "ready": "The switch to the new API sits behind a flag, waiting on an "
                "OK from the tech lead.",
                "waiting": "ACME-51, invoice rounding: the finance lead picks between the "
                "customer's currency and two decimals.",
            },
        ),
        (
            today,
            "Webhook retries: working, tests next",
            {
                "done": "ACME-43: failed webhook deliveries now retry five times with a growing "
                "wait, so a short outage no longer loses events (billing-api, PR #131).",
                "waiting": "ACME-42: the billing API PR still needs a review from the tech lead.",
            },
        ),
    ):
        sessions.save(
            db,
            "demo-evening",
            "Acme Robotics",
            title=title,
            day=day_.isoformat(),
            source=SOURCE,
            **parts,
        )
    n_tokens = _seed_tokens(db, today, tz)
    # A user to open the board with. Only ever made by seeding: never use it for real data.
    from . import users

    demo_user = ""
    if users.find(db, "demo") is None:
        users.create(db, "demo", "demo", strict=False)
        demo_user = " and a sign-in user demo / demo"
    return (
        f"seeded {len(PROJECTS)} projects for 4 made-up clients, {n_handoffs} handoffs, "
        f"{n_events} activity events, {n_tokens} replies' token counts, 2 decisions, "
        f"3 questions, 2 changes, 2 standups and 2 session updates{demo_user}"
    )


#: Made-up token use per project: (folder, ticket, replies a working day, model).
TOKEN_WORK = [
    ("billing-api", "ACME-42", 34, "claude-opus-5-5"),
    ("billing-api", "ACME-43", 12, "claude-sonnet-5-5"),
    ("mobile-app", "MOB-7", 16, "claude-opus-5-5"),
    ("data-pipeline", "GLX-104", 14, "claude-sonnet-5-5"),
    ("initech-site", "", 6, "claude-haiku-5-5"),
    ("labs-app", "", 18, "claude-opus-5-5"),
    ("scratch-notes", "", 3, "claude-sonnet-5-5"),
]


def _seed_tokens(db: Session, today: date, tz) -> int:
    """Two months of made-up token counts, the same every time, and a made-up subscription."""
    import random

    from .models import TokenUse
    from .rules import ticket_in_branch
    from .service import _set_meta_json
    from .timetrack import _project_for
    from .tokenuse import SUBSCRIPTION_KEY

    if db.scalar(select(TokenUse.id).where(TokenUse.key.like("demo:%")).limit(1)):
        return 0  # seeded before (--force)
    rnd = random.Random(42)
    n = 0
    start = today.replace(day=1) - timedelta(days=40)
    d = start
    while d <= today:
        if d.weekday() < 5:
            for w, (folder, ticket, per_day, model) in enumerate(TOKEN_WORK):
                p = _project_for(db, folder)
                for i in range(rnd.randint(per_day // 2, per_day)):
                    at = datetime.combine(d, datetime.min.time(), tzinfo=tz).replace(
                        hour=9 + i % 8, minute=(i * 7) % 60
                    )
                    if at > datetime.now(tz):
                        continue
                    db.add(
                        TokenUse(
                            key=f"demo:{w}:{d}:{i}",
                            at=at,
                            tool="claude",
                            session_id=f"demo-{folder}-{d}",
                            model=model,
                            fast=False,
                            dir=folder,
                            project_id=p.id if p else None,
                            tracker_id=ticket_in_branch(ticket) if ticket else None,
                            input=rnd.randint(2, 40),
                            cache_write_5m=0,
                            cache_write_1h=rnd.randint(500, 12_000),
                            cache_read=rnd.randint(30_000, 160_000),
                            output=rnd.randint(150, 2_500),
                        )
                    )
                    n += 1
        d += timedelta(days=1)
    from .service import _meta_json

    if not _meta_json(db, SUBSCRIPTION_KEY):  # never over one you set
        first = start.replace(day=1).strftime("%Y-%m")
        _set_meta_json(db, SUBSCRIPTION_KEY, {"plans": [{"from": first, "usd": 100.0}]})
    return n
