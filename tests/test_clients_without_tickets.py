"""A client that doesn't work in tickets (your own company, say) next to one that does."""

from __future__ import annotations

from ledger import service, timetrack
from ledger.db import session


def test_branch_tickets_can_be_switched_off_per_client(s):
    with session() as db:
        service.add_project(db, "api", client="Acme Robotics", dirs=["api"])
        service.add_project(db, "media", client="Home Lab", dirs=["media"])
        service.set_branch_tickets(db, "Home Lab", False, source="test")
        a = timetrack.record(
            db, dir="api", branch="feature/acme-7-retry", session_id="s1", event="UserPromptSubmit"
        )
        b = timetrack.record(
            db,
            dir="media",
            branch="feature/radarr-7-upgrade",
            session_id="s2",
            event="UserPromptSubmit",
        )
        db.commit()
        assert (a.tracker_id, a.branch_label) == ("ACME-7", None)
        assert (b.tracker_id, b.branch_label) == (None, "another branch")
        assert service.branch_tickets(db, "acme robotics") and not service.branch_tickets(
            db, "Home Lab"
        )


def test_no_standup_and_projects_by_name_for_a_client_without_tickets(s, board):
    with session() as db:
        service.add_project(db, "media", client="Home Lab", dirs=["media"])
        service.add_project(db, "dns", client="Home Lab", dirs=["dns"])
        for d, sid in (("media", "m"), ("dns", "d")):
            from datetime import UTC, datetime, timedelta

            t = datetime.now(UTC) - timedelta(minutes=40)
            timetrack.record(
                db, dir=d, branch="main", session_id=sid, event="UserPromptSubmit", at=t
            )
            timetrack.record(
                db, dir=d, branch="main", session_id=sid, event="Stop", at=t + timedelta(minutes=30)
            )
        db.commit()
    today = board.get("/?client=Home+Lab").text
    assert "<h2>Standup</h2>" not in today
    assert "No ticket" not in today and "media" in today
    week = board.get("/week?client=Home+Lab").text
    assert ">media</a>" in week or ">dns</a>" in week, "at the same time: counted once"
    assert "No ticket" not in week and 'class="t"' not in week
