"""A client's name: one spelling per client, and renaming a client with everything under it."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from sqlalchemy import select
from typer.testing import CliRunner

from ledger import service, sessions, tracker
from ledger.cli import app
from ledger.db import session
from ledger.models import EnteredDay, Project, SessionUpdate, StandupNote

DAY = date(2026, 12, 9)


def _entered(db, client, d=DAY):
    db.add(
        EnteredDay(
            client=client,
            day=d,
            minutes=60,
            rows_hash="x",
            entries="[]",
            entered_by="cli",
            entered_at=datetime.now(UTC),
        )
    )


def test_a_client_keeps_one_spelling(s):
    """#108: a project given an existing client in other capitals joins that client, instead of
    splitting it into a second picker entry; a client's only project can still respell it."""
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics")
        p = service.add_project(db, "web-app", client=" acme  robotics ")
        assert p.client == "Acme Robotics"
        p = service.update_project(db, "web-app", source="cli", client="ACME ROBOTICS")
        assert p.client == "Acme Robotics"
        service.add_project(db, "portal", client="Initech")
        p = service.update_project(db, "portal", source="cli", client="INITECH")
        assert p.client == "INITECH", "its only project: the new spelling stands"
        assert service.client_name(db, "acme robotics") == "Acme Robotics"


def test_renaming_a_client_moves_everything_kept_under_its_name(s):
    """#108: `ledger client rename` moves a client's projects, entered days, standup notes,
    session updates, tracker and rounding, people, standup days, reminder, parent links and
    branch-ticket setting to the new name in one go."""
    with session() as db:
        service.add_project(db, "site", client="Globex")
        service.add_project(db, "labs-app", client="Globex Labs")
        service.set_parent(db, "Globex Labs", "Globex", source="cli")
        tracker.save(db, "Globex", name="Harvest", round_minutes=15)
        service.set_standup_days(db, "Globex", ["tue"], source="cli")
        sessions.set_reminder(db, "Globex", "16:00", source="cli")
        service.set_people(db, "Globex", "lead = Sam", True, source="cli")
        service.set_branch_tickets(db, "Globex", False, source="cli")
        _entered(db, "Globex")
        db.add(StandupNote(client="Globex", day=DAY, today="Retries", saved_by="cli"))
        db.add(SessionUpdate(session_id="s1", client="Globex", day=DAY, title="t", saved_by="cli"))

    r = CliRunner().invoke(app, ["client", "rename", "globex", "Globex Corp"])
    assert r.exit_code == 0, r.output
    assert "Globex is now Globex Corp." in r.output
    with session() as db:
        site = db.scalars(select(Project).where(Project.name == "site")).one()
        assert site.client == "Globex Corp"
        t = tracker.get(db, "Globex Corp")
        assert (t["name"], t["round_minutes"]) == ("Harvest", 15)
        assert tracker.get(db, "Globex")["name"] != "Harvest"
        assert service.sub_clients(db, "Globex Corp") == ["Globex Labs"]
        assert service.parent_of(db, "Globex Labs") == "Globex Corp"
        assert service.standup_weekdays(db, "Globex Corp") == {1}
        assert sessions.reminder_time(db, "Globex Corp") == "16:00"
        assert [p["role"] for p in service.people(db, "Globex Corp")["people"]] == ["lead"]
        assert service.branch_tickets(db, "Globex Corp") is False
        for model in (EnteredDay, StandupNote, SessionUpdate):
            assert db.scalars(select(model.client)).all() == ["Globex Corp"], model

    r = CliRunner().invoke(app, ["client", "rename", "Globex Labs", "Globex Research"])
    assert r.exit_code == 0, r.output
    with session() as db:
        assert service.parent_of(db, "Globex Research") == "Globex Corp"
        assert service.sub_clients(db, "Globex Corp") == ["Globex Research"]


def test_a_client_split_by_a_capital_is_joined_and_clashes_are_refused(s):
    """#108: renaming one spelling to the other joins them, rows and all; when both spellings
    have a row for the same day, or the new name is another client's, nothing changes."""
    with session() as db:
        db.add(Project(name="billing-api", client="Acme", status="active", priority=3))
        db.add(Project(name="web-app", client="acme", status="active", priority=3))
        db.add(Project(name="portal", client="Initech", status="active", priority=3))
        _entered(db, "Acme")
        _entered(db, "acme")

    with session() as db:
        with pytest.raises(service.WriteRefused, match="entered_days 2026-12-09"):
            service.rename_client(db, "acme", "Acme", source="cli")
        with pytest.raises(service.WriteRefused, match="already a client"):
            service.rename_client(db, "acme", "initech", source="cli")
    with session() as db:
        assert sorted(db.scalars(select(Project.client))) == ["Acme", "Initech", "acme"]
        db.delete(db.scalars(select(EnteredDay).where(EnteredDay.client == "acme")).one())
        _entered(db, "acme", date(2026, 12, 10))

    with session() as db:
        assert service.rename_client(db, "acme", "Acme", source="cli") == ("Acme", "Acme")
    with session() as db:
        assert sorted(db.scalars(select(Project.client))) == ["Acme", "Acme", "Initech"]
        assert db.scalars(select(EnteredDay.client)).all() == ["Acme", "Acme"]
