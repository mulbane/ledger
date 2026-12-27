"""How many queries the main pages run on the demo's data (#105), and that what a page read keeps
never hides a write."""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import event

from ledger import demo, service, timetrack
from ledger.db import engine, session
from ledger.kept import page_read

#: Measured on the demo's data, with room to spare: well under what they were before (#105).
#: The demo is laid out from today, so with `unentered_days` the counts change with the weekday:
#: these hold on every day of the week (the most is on a Monday: the week for all clients ran 519).
PAGES = {
    "/": (140, 350),
    "/standups": (50, 110),
    "/week?client=Acme+Robotics": (120, 210),
    "/week?client=All+clients": (260, 600),
    "/time/{d}?client=Acme+Robotics": (60, 125),
    "/time/{d}?client=All+clients": (70, 310),
}


@pytest.fixture
def counted():
    n = [0]

    def count(*_):
        n[0] += 1

    event.listen(engine(), "before_cursor_execute", count)
    yield n
    event.remove(engine(), "before_cursor_execute", count)


def test_the_main_pages_run_a_bounded_number_of_queries(s, board, monkeypatch, counted):
    with session() as db:
        demo.seed(db)
    d = (datetime.now(ZoneInfo(s.timezone)) - timedelta(days=1)).date()
    for carry in (False, True):
        if carry:
            monkeypatch.setattr(s, "round_carry", True)
            monkeypatch.setattr(s, "unentered_days", 14)
        for page, limits in PAGES.items():
            timetrack._UNENTERED.clear()
            counted[0] = 0
            assert board.get(page.format(d=d)).status_code == 200
            assert counted[0] <= limits[carry], (page, carry, counted[0])


def test_a_page_read_sees_what_was_written_during_it(s):
    tz = ZoneInfo(s.timezone)
    d = datetime.now(tz).date() - timedelta(days=1)
    nine = datetime(d.year, d.month, d.day, 9, 0, tzinfo=tz)
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics")
    with page_read(), session() as db:
        assert timetrack.day(db, "Acme Robotics", d)["minutes"] == 0
        assert timetrack.day(db, "Acme Robotics", d) is not timetrack.day(db, "Acme Robotics", d)
        timetrack.add_entry(db, "billing-api", nine, nine + timedelta(hours=1), "ACME-1")
        db.flush()
        assert timetrack.day(db, "Acme Robotics", d)["minutes"] == 60
