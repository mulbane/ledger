"""Time spent on a project over its life: tracked time, and estimates from commit history
before tracking began, always kept apart."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from typer.testing import CliRunner

from ledger import rules, service, spent
from ledger.cli import app
from ledger.db import session
from ledger.models import ActivityEvent


def test_commits_close_together_are_one_stretch():
    t = datetime(2026, 10, 5, 14, 0, tzinfo=UTC)
    times = [
        t,
        t + timedelta(minutes=50),
        t + timedelta(hours=3, minutes=40),
        t + timedelta(days=1),
    ]
    assert rules.work_from_commits(times) == [
        (t - timedelta(minutes=30), t + timedelta(minutes=50), 2),
        (t + timedelta(hours=3, minutes=10), t + timedelta(hours=3, minutes=40), 1),
        (t + timedelta(days=1, minutes=-30), t + timedelta(days=1), 1),
    ]


def _track(db, project_id, at, minutes):
    """Turns of at most an hour each, prompt then reply, back to back."""
    t = at
    while t < at + timedelta(minutes=minutes):
        for event, when in (("prompt", t), ("stop", t + timedelta(minutes=60))):
            db.add(
                ActivityEvent(
                    at=when,
                    event=event,
                    session_id="s1",
                    dir="api",
                    project_id=project_id,
                    source="import",
                )
            )
        t += timedelta(minutes=60)
    db.commit()


def test_estimates_cover_only_before_tracking_and_show_apart(s, board):
    tracked_day = datetime(2026, 11, 10, 15, 0, tzinfo=UTC)
    with session() as db:
        p = service.add_project(db, "api", client="Acme Robotics", dirs=["api"])
        _track(db, p.id, tracked_day, 120)
    commits = [
        datetime(2026, 10, 5, 14, 0, tzinfo=UTC),
        datetime(2026, 10, 5, 15, 30, tzinfo=UTC),  # same stretch: 2h with the lead
        datetime(2026, 11, 10, 15, 30, tzinfo=UTC),  # after tracking began: not estimated
    ]
    stdin = "\n".join(c.isoformat() for c in commits) + "\n"
    r = CliRunner().invoke(app, ["estimate", "git", "api"], input=stdin)
    assert r.exit_code == 0, r.output
    assert "2 commits" in r.output and "about 2.0 hours" in r.output
    # Running it again replaces the estimate rather than adding to it.
    assert CliRunner().invoke(app, ["estimate", "git", "api"], input=stdin).exit_code == 0
    with session() as db:
        sm = spent.summary(db, "api", today=date(2026, 11, 12))
    assert sm["tracked"] == 2.0 and sm["estimated"] == 2.0
    assert [(m["label"], m["tracked"], m["estimated"]) for m in sm["months"]] == [
        ("Nov 2026", 2.0, 0.0),
        ("Oct 2026", 0.0, 2.0),
    ]
    assert sm["first"] == date(2026, 10, 5) and sm["tracking_began"] == date(2026, 11, 10)

    page = board.get("/projects/api").text
    assert "Time spent" in page and "2.0h tracked" in page and "estimated from git history" in page
    csv = board.get("/export/time.csv?project=api&start=2026-10-01&end=2026-11-12").text
    lines = csv.strip().splitlines()
    assert len(lines) == 3, csv
    assert "estimated from git" in lines[1] and "2 commits" in lines[1]
    assert "sessions" in lines[2]
    # Estimates are never billed: the day's time and the client's CSV don't see them.
    client_csv = board.get("/export/time.csv?client=Acme+Robotics&start=2026-10-01&end=2026-10-31")
    assert client_csv.text.strip().count("\n") == 0

    r = CliRunner().invoke(app, ["spent", "api"])
    assert r.exit_code == 0 and "estimated from git" in r.output, r.output
    assert CliRunner().invoke(app, ["estimate", "clear", "api"]).output.startswith("Removed 1")


def test_history_link_on_the_project_page(s, board, monkeypatch):
    with session() as db:
        service.add_project(db, "api", client="Acme Robotics", dirs=["api"])
    assert "History →" not in board.get("/projects/api").text
    monkeypatch.setattr(s, "history_url", "https://tracker.example.com/p/{project}")
    assert 'href="https://tracker.example.com/p/api"' in board.get("/projects/api").text
