"""The Week page: hours, AI usage and tickets by client and project."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from ledger import service, timetrack, tokenuse, tracker, weekview, work
from ledger.db import session

TODAY = date.today()
#: Last week's Monday: wholly in the past, whatever day the tests run.
MONDAY = TODAY - timedelta(days=TODAY.weekday() + 7)


def _at(s, day: int, hour: int, minute: int = 0) -> datetime:
    d = datetime.combine(MONDAY + timedelta(days=day), datetime.min.time())
    return d.replace(hour=hour, minute=minute, tzinfo=ZoneInfo(s.timezone))


def _entry(s, db, project, day, hour, minutes, ticket=None, note=""):
    t = _at(s, day, hour)
    timetrack.add_entry(db, project, t, t + timedelta(minutes=minutes), ticket, note)


def _handoff(s, db, project, ticket, state, day, update="", title=""):
    work.record(
        db,
        project,
        tracker_id=ticket,
        state=state,
        source="mcp",
        at=_at(s, day, 12),
        update=update,
        title=title,
    )
    db.flush()


def _tokens(s, key, folder, day):
    return {
        "key": key,
        "at": _at(s, day, 12).astimezone(UTC).isoformat(),
        "tool": "claude",
        "session_id": "s",
        "dir": folder,
        "branch": "",
        "model": "claude-opus-5-5",
        "output": 1_000_000,
    }


def test_each_ticket_once_with_its_last_state_and_update(s, board):
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        _handoff(s, db, "billing-api", "ACME-1", "started", 0, "First line.", "Retry webhooks")
        _handoff(s, db, "billing-api", "ACME-1", "in review", 1, "Latest line.")
        _handoff(s, db, "billing-api", "ACME-1", "in review", 2)
        _handoff(s, db, "billing-api", "ACME-2", "in progress", 1)
        _handoff(s, db, "billing-api", "ACME-2", "done", 3, "Shipped it.")
        # Done the week before, with a note this week: not finished this week.
        _handoff(s, db, "billing-api", "ACME-3", "done", -3)
        _handoff(s, db, "billing-api", "ACME-3", "done", 1, "A late note.")
        # Done, then reopened: not finished either.
        _handoff(s, db, "billing-api", "ACME-4", "done", 1)
        _handoff(s, db, "billing-api", "ACME-4", "in progress", 2)
        # Moved only the week before: not listed.
        _handoff(s, db, "billing-api", "ACME-5", "started", -3, "Old line.")
        _entry(s, db, "billing-api", 1, 9, 120, "ACME-1")
        _entry(s, db, "billing-api", 2, 9, 60, "ACME-4")
    with session() as db:
        w = weekview.build(db, "Acme Robotics", MONDAY + timedelta(days=4))
        assert (w["monday"], w["finished"], w["others_moved"]) == (MONDAY, 1, 3)
        rows = w["cards"][0]["projects"][0]["tickets"]
        assert [t["tracker_id"] for t in rows] == ["ACME-2", "ACME-1", "ACME-4", "ACME-3"]
        assert (rows[1]["state"], rows[1]["latest"]) == ("in review", "Latest line.")
        before = weekview.build(db, "Acme Robotics", MONDAY - timedelta(days=1))
        states = {t["tracker_id"]: t["state"] for t in before["cards"][0]["projects"][0]["tickets"]}
        assert states == {"ACME-3": "done", "ACME-5": "started"}, "as they stood that week"
    page = board.get(f"/week?of={MONDAY}&client=Acme+Robotics").text
    assert "Retry webhooks" in page and "Latest line." in page and "First line." not in page
    assert "3 others moved" in page and "ACME-5" not in page


def test_more_than_six_tickets_fold_with_their_hours(s, board):
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        for i in range(8):
            _entry(s, db, "billing-api", i % 5, 9 + i // 5 * 3, 120 - 15 * i, f"ACME-{i + 1}")
    page = board.get(f"/week?of={MONDAY}&client=Acme+Robotics").text
    assert "2 more tickets, 0h 45m</summary>" in page
    assert page.index("ACME-6<") < page.index("2 more tickets") < page.index("ACME-7<")


def test_a_tracker_total_shows_ledgers_record_beside_it_when_they_differ(s, board):
    """For one client, and for all of them: the same total either way."""
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        service.add_project(db, "etl", client="Globex", dirs=["etl"])
        tracker.save(db, "Acme Robotics", name="Harvest")
        _entry(s, db, "billing-api", 0, 9, 60, "ACME-1")
        _entry(s, db, "billing-api", 1, 9, 60, "ACME-1")
        _entry(s, db, "etl", 1, 13, 30, "GLX-1")
    one = f"/week?of={MONDAY}&client=Acme+Robotics"
    assert "Ledger's record" not in board.get(one).text, "nothing in the tracker, nothing to say"
    with session() as db:
        timetrack.mark_entered(
            db,
            "Acme Robotics",
            MONDAY,
            source="mcp",
            entries=[
                {
                    "start": _at(s, 0, 9).isoformat(),
                    "end": _at(s, 0, 11).isoformat(),
                    "project": "billing-api",
                    "description": "ACME-1 and a meeting",
                }
            ],
        )
    page = board.get(one).text
    assert "<strong>3h 00m</strong>" in page and "Ledger's record 2h 00m" in page
    link = '<a href="/time/{}?client=Acme%20Robotics">{}</a>'
    assert f"In Harvest: {link.format(MONDAY, 'Mon')}." in page
    assert f"Not in yet: {link.format(MONDAY + timedelta(days=1), 'Tue')}." in page
    page = board.get(f"/week?of={MONDAY}&client=All+clients").text
    assert "<strong>3h 30m</strong>" in page and "Ledger's record 2h 30m" in page
    sunday = MONDAY + timedelta(days=6)
    csv = board.get(f"/export/time.csv?start={MONDAY}&end={sunday}&client=All%20clients").text
    assert "Acme Robotics" in csv and "Globex" in csv
    with session() as db:
        w = timetrack.week(db, timetrack.ALL, MONDAY)
        assert w["by_client"] == [("Acme Robotics", 180), ("Globex", 30)]
        assert (w["minutes"], w["ledger_minutes"]) == (210, 150)


def test_ai_usage_and_folders_of_no_project(s, board):
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        service.add_project(db, "site", client="Initech", dirs=["site"])
        service.add_project(db, "quiet", client="Globex", dirs=["quiet"])
        tokenuse.record_batch(
            db,
            [
                _tokens(s, "a", "billing-api", 1),
                _tokens(s, "b", "site", 2),
                _tokens(s, "c", "nowhere", 3),
                _tokens(s, "d", "site", -1),
            ],
        )
    page = board.get(f"/week?of={MONDAY}&client=Acme+Robotics").text
    assert "$20.00 API" in page and "yours" not in page and "Say what you pay" in page
    assert (
        "nowhere" not in page
        and "Initech" not in page.split("<main>")[1].split("</main>")[0].split("</main>")[0]
    )
    with session() as db:
        tokenuse.set_subscription(db, f"{MONDAY - timedelta(days=40):%Y-%m}: 100", source="board")
        w = weekview.build(db, timetrack.ALL, MONDAY)
        assert w["usage"]["api_usd"] == pytest.approx(60), "this week's only"
        parts = [c["usage"]["share_usd"] for c in [*w["cards"], *w["unmatched"]]]
        assert sum(parts) == pytest.approx(w["usage"]["share_usd"])
        assert {c["client"] for c in w["cards"]} == {"Acme Robotics", "Initech"}, "quiet: no card"
    page = board.get(f"/week?of={MONDAY}&client=All+clients").text
    assert "Folders that match no project" in page and "nowhere" in page and " yours" in page


def test_a_client_inside_another_is_in_its_parents_card(s, board):
    with session() as db:
        service.add_project(db, "site", client="Globex", dirs=["site"])
        service.add_project(db, "labs-app", client="Globex Labs", dirs=["labs-app"])
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        service.set_parent(db, "Globex Labs", "Globex", source="test")
        _entry(s, db, "site", 1, 9, 60)
        _entry(s, db, "labs-app", 1, 11, 30)
        _entry(s, db, "billing-api", 1, 13, 30)
    with session() as db:
        w = weekview.build(db, timetrack.ALL, MONDAY)
        assert [(c["client"], c["minutes"]) for c in w["cards"]] == [
            ("Globex", 90),
            ("Acme Robotics", 30),
        ]
        assert [c["client"] for c in weekview.build(db, "Globex Labs", MONDAY)["cards"]] == [
            "Globex Labs"
        ]
    page = board.get(f"/week?of={MONDAY}&client=Globex").text
    assert "Globex Labs is inside Globex and counts in its total." in page


def test_the_old_address_goes_to_the_week_with_its_week_and_client(board):
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        service.add_project(db, "site", client="Initech", dirs=["site"])
    q = "of=2026-03-04&client=Acme%20Robotics"
    r = board.get(f"/time-week?{q}", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == f"/week?{q}"
    page = board.get(f"/time-week?{q}").text
    assert "<h1>Week of March 2</h1>" in page and "Nothing this week." in page
    assert 'class="nav on" href="/week?client=Acme%20Robotics"' in page
    assert "client=All%20clients" in page, "every client at once is offered"
    assert 'href="/week?of=2026-02-23&client=Acme%20Robotics"' in page
    assert board.get("/week?of=nonsense").status_code == 404


def test_the_old_address_needs_sign_in(anonymous):
    r = anonymous.get("/time-week", follow_redirects=False)
    assert "/login" in r.headers["location"] or "/setup" in r.headers["location"]
