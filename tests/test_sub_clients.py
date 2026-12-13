"""A client that's part of another: its own views, counted in the parent's, standup days."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from typer.testing import CliRunner

from ledger import service, timetrack, work
from ledger.cli import app
from ledger.db import session


def _work(db, folder, at, minutes):
    timetrack.record(
        db, dir=folder, branch="main", session_id=folder, event="UserPromptSubmit", at=at
    )
    timetrack.record(
        db,
        dir=folder,
        branch="main",
        session_id=folder,
        event="Stop",
        at=at + timedelta(minutes=minutes),
    )


def test_a_sub_client_counts_in_its_parent(s, board):
    d = date(2026, 12, 9)
    t = datetime(2026, 12, 9, 15, 0, tzinfo=UTC)
    with session() as db:
        service.add_project(db, "site", client="Globex", dirs=["site"])
        service.add_project(db, "labs-app", client="Globex Labs", dirs=["labs-app"])
        _work(db, "site", t, 60)
        _work(db, "labs-app", t + timedelta(hours=2), 30)
        db.commit()
    r = CliRunner().invoke(app, ["client", "parent", "Globex Labs", "Globex"])
    assert r.exit_code == 0, r.output
    with session() as db:
        parent = timetrack.day(db, "Globex", d)
        own = timetrack.day_own(db, "Globex", d)
        sub = timetrack.day(db, "Globex Labs", d)
        everyone = timetrack.day(db, timetrack.ALL, d)
        assert parent["minutes"] == 90 and own["minutes"] == 60 and sub["minutes"] == 30
        assert dict(parent["by_client"]) == {"Globex": 60, "Globex Labs": 30}
        assert everyone["minutes"] == 90, "All counts each client once"
        assert {p.name for p in timetrack.mine(db, "Globex")} == {"site", "labs-app"}
        with pytest.raises(service.WriteRefused):
            service.set_parent(db, "Globex", "Globex Labs", source="test")
    week = board.get("/time-week?client=Globex&of=2026-12-09").text
    assert "Globex Labs" in week
    # Undo.
    assert CliRunner().invoke(app, ["client", "parent", "Globex Labs"]).exit_code == 0
    with session() as db:
        assert timetrack.day(db, "Globex", d)["minutes"] == 60


def test_standup_days_per_client(s, board):
    monday, tuesday = date(2026, 12, 14), date(2026, 12, 15)
    with session() as db:
        service.add_project(db, "labs-app", client="Globex Labs", dirs=["labs-app"])
        service.add_project(db, "api", client="Acme Robotics", dirs=["api"])
    assert (
        CliRunner().invoke(app, ["client", "standup", "Globex Labs", "--days", "mon"]).exit_code
        == 0
    )
    with session() as db:
        assert work.is_standup_day(monday, db, "Globex Labs")
        assert not work.is_standup_day(tuesday, db, "Globex Labs")
        assert work.is_standup_day(tuesday, db, "Acme Robotics"), "the default"
    r = board.post(
        "/clients/setup",
        data={"client": "Acme Robotics", "standup": "set"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    with session() as db:
        assert not work.is_standup_day(tuesday, db, "Acme Robotics"), "no days ticked: none"
    page = board.get("/projects?client=Globex+Labs").text
    assert 'data-dialog="dlg-client"' in page and 'id="dlg-standup"' in page


def test_every_other_week_and_the_span_it_covers(s, board):
    """A fortnightly Monday standup: on the right Mondays only, covering everything since the
    last meeting, with a card even for a client without tickets."""
    from ledger import work as w

    with session() as db:
        service.add_project(db, "labs-app", client="Globex Labs", dirs=["labs-app"])
        service.set_standup_days(
            db, "Globex Labs", ["mon"], source="test", every=2, start=date(2026, 11, 30)
        )
        assert w.is_standup_day(date(2026, 12, 14), db, "Globex Labs")
        assert not w.is_standup_day(date(2026, 12, 7), db, "Globex Labs")
        assert w.previous_standup(db, "Globex Labs", date(2026, 12, 14)) == date(2026, 11, 30)
        with pytest.raises(service.WriteRefused):
            service.set_standup_days(db, "Globex Labs", ["mon"], source="test", every=2)
        w.record(
            db,
            "labs-app",
            tracker_id="LAB-1",
            state="started",
            source="mcp",
            at="2026-12-02T15:00:00+00:00",
        )
        w.record(
            db,
            "labs-app",
            tracker_id="LAB-1",
            state="done",
            source="mcp",
            at="2026-12-09T15:00:00+00:00",
            update="Shipped the signup flow",
        )
        facts = w.standup(db, "Globex Labs", date(2026, 12, 14))
        assert (facts["day"], facts["until"]) == ("2026-11-30", "2026-12-14")
        assert [m["tracker_id"] for m in facts["moved"]] == ["LAB-1"]
        assert w.draft(db, "Globex Labs", date(2026, 12, 14))["since"] == "Since Mon Nov 30"
