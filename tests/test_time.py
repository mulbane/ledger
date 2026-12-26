"""Time from session activity, hand entries, proposals and the Toggl flow."""

from __future__ import annotations

import html
import json
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from ledger import service, timetrack, tokens, work
from ledger.db import session
from ledger.models import ActivityEvent, EnteredDay, TimeEntry


@pytest.fixture
def token():
    with session() as db:
        _, t = tokens.new(db, "test")
    return t


def test_time_from_session_activity_through_to_toggl(s, board, token):
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
    hook = board.get("/api/time/hook.sh").text
    assert "/api/activity" in hook and "exit 0" in hook and token not in hook
    body = {
        "dir": "billing-api",
        "branch": "feature/abc-12-thing",
        "session_id": "s1",
        "event": "UserPromptSubmit",
    }
    assert board.post("/api/activity", json=body).status_code == 401
    auth = {"authorization": f"Bearer {token}"}
    assert board.post("/api/activity", json=body, headers=auth).json() == {
        "recorded": True,
        "matched": True,
    }
    assert board.post("/api/activity", json={**body, "event": "x"}, headers=auth).status_code == 400
    board.post("/api/activity", json={**body, "dir": "docs", "session_id": "s2"}, headers=auth)
    tz = ZoneInfo(s.timezone)
    d = datetime.now(tz).date()
    base = datetime.combine(d, datetime.min.time(), tzinfo=tz) + timedelta(hours=9)
    with session() as db:
        db.query(ActivityEvent).delete()
        for minutes, kind in ((0, "prompt"), (10, "stop"), (15, "prompt"), (45, "stop")):
            timetrack.record(
                db,
                dir="billing-api",
                branch="feature/abc-12-x",
                session_id="s1",
                event=kind,
                at=base + timedelta(minutes=minutes),
            )
        timetrack.record(
            db, dir="docs", branch="", session_id="s2", event="prompt", at=base + timedelta(hours=2)
        )
        timetrack.add_entry(
            db,
            "billing-api",
            base + timedelta(minutes=30),
            base + timedelta(minutes=60),
            note="sync",
        )
    with session() as db:
        v = timetrack.day(db, "Acme Robotics", d)
        assert [(r["kind"], r["minutes"]) for r in v["rows"]] == [("computed", 30), ("entry", 30)]
        assert v["rows"][0]["tracker_id"] == "ABC-12" and v["unassigned"] == {"docs": 1}
        assert v["minutes"] == 60
    page = board.get(f"/time/{d.isoformat()}?client=Acme Robotics").text
    assert "ABC-12" in page and "Not in Toggl yet" in page and "docs" in page and "Correct" in page
    with session() as db:
        out = timetrack.for_session(timetrack.day(db, "Acme Robotics", d))
        assert out["rows"][0]["ticket"] == "ABC-12" and out["already_entered"] is None
        timetrack.mark_entered(db, "Acme Robotics", d, source="mcp")
    with session() as db:
        assert timetrack.day(db, "Acme Robotics", d)["entered"]["changed"] is False
        timetrack.add_entry(db, "billing-api", base + timedelta(hours=3), base + timedelta(hours=4))
    with session() as db:
        assert timetrack.day(db, "Acme Robotics", d)["entered"]["changed"] is True
        w = timetrack.week(db, "Acme Robotics", d)
        assert any(x["entered"] for x in w["days"]) and w["minutes"] == 120
    week = board.get(f"/week?of={d.isoformat()}&client=Acme Robotics").text
    assert "changed since entered" in week
    r = board.post(
        "/time/assign",
        data={"dir": "docs", "project": "billing-api", "day": d.isoformat(), "client": "x"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    with session() as db:
        assert service.find(db, "billing-api").dirs == ["billing-api", "docs"]
        assert timetrack.day(db, "Acme Robotics", d)["unassigned"] == {}


def test_without_a_time_tracker_nothing_is_entered(s, monkeypatch, board):
    monkeypatch.setattr(s, "time_tracker", "")
    monkeypatch.setattr(s, "time_tracker", "")
    tz = ZoneInfo(s.timezone)
    d = (datetime.now(tz) - timedelta(days=1)).date()
    t0 = datetime.combine(d, datetime.min.time(), tzinfo=tz).replace(hour=9)
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics")
        timetrack.add_entry(db, "billing-api", t0, t0 + timedelta(hours=1))
    with session() as db, pytest.raises(service.WriteRefused, match="No time tracker"):
        timetrack.mark_entered(db, "Acme Robotics", d, source="mcp")
    assert "Toggl" not in board.get(f"/time/{d.isoformat()}").text


def test_the_importer_fills_in_history_and_record_time_waits_to_be_kept(s, board, token):
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
    tz = ZoneInfo(s.timezone)
    d = (datetime.now(tz) - timedelta(days=2)).date()
    t0 = datetime.combine(d, datetime.min.time(), tzinfo=tz) + timedelta(hours=10)

    def iso(minutes):
        return (t0 + timedelta(minutes=minutes)).astimezone(UTC).isoformat()

    ev = {"dir": "billing-api", "branch": "feature/abc-3-x", "session_id": "old"}
    batch = {
        "events": [
            {**ev, "event": "prompt", "at": iso(0)},
            {**ev, "event": "stop", "at": iso(25)},
            {**ev, "event": "prompt", "at": (datetime.now(UTC) + timedelta(days=1)).isoformat()},
            {**ev, "event": "prompt", "at": "not a time"},
        ]
    }
    auth = {"authorization": f"Bearer {token}"}
    assert board.post("/api/activity/batch", json=batch).status_code == 401
    assert board.post("/api/activity/batch", json=batch, headers=auth).json() == {
        "added": 2,
        "skipped": 2,
    }
    assert board.post("/api/activity/batch", json=batch, headers=auth).json() == {
        "added": 0,
        "skipped": 4,
    }
    script = board.get("/api/time/import.py").text
    assert "/api/activity/batch" in script and token not in script
    with session() as db:
        v = timetrack.day(db, "Acme Robotics", d)
        assert [(r["tracker_id"], r["minutes"]) for r in v["rows"]] == [("ABC-3", 30)]
        assert v["imported"] == 2
        p = timetrack.propose(
            db, "billing-api", t0 + timedelta(hours=2), t0 + timedelta(hours=3), note="call"
        )
        db.flush()
        pid = p.id
        with pytest.raises(service.WriteRefused, match="future"):
            timetrack.propose(
                db, "billing-api", datetime.now(UTC), datetime.now(UTC) + timedelta(hours=1)
            )
    with session() as db:
        v = timetrack.day(db, "Acme Robotics", d)
        assert v["minutes"] == 30 and [x.id for x in v["proposals"]] == [pid], "not counted yet"
    assert "Proposed by a session" in board.get(f"/time/{d.isoformat()}").text
    board.post(f"/time/entries/{pid}/keep", data={"keep": "yes", "client": "Acme Robotics"})
    with session() as db:
        v = timetrack.day(db, "Acme Robotics", d)
        assert v["minutes"] == 90 and v["proposals"] == []


def test_unbillable_time_cuts_what_it_overlaps(s, board):
    tz = ZoneInfo(s.timezone)
    d = datetime.now(tz).date()
    t0 = datetime.combine(d, datetime.min.time(), tzinfo=tz) + timedelta(hours=9)
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics")
        timetrack.add_entry(db, "billing-api", t0, t0 + timedelta(hours=1), "ABC-1")
        timetrack.exclude(
            db,
            "Acme Robotics",
            t0 + timedelta(minutes=20),
            t0 + timedelta(minutes=30),
            "laptop update",
        )
    with session() as db:
        v = timetrack.day(db, "Acme Robotics", d)
        assert v["minutes"] == 45 and len(v["excluded"]) == 1, "the exclusion cuts it; 50 -> 45"
    assert "Not billable" in board.get(f"/time/{d.isoformat()}").text


def test_a_correction_never_bills_over_a_not_billable_stretch(s, board):
    """#75: a not-billable stretch wins over a correction, whichever was entered first."""
    tz = ZoneInfo(s.timezone)
    d = datetime.now(tz).date()
    t0 = datetime.combine(d, datetime.min.time(), tzinfo=tz) + timedelta(hours=9)
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics")
        timetrack.exclude(
            db, "Acme Robotics", t0 + timedelta(minutes=90), t0 + timedelta(minutes=120), "errand"
        )
    board.post(
        f"/time/{d.isoformat()}/entries",
        data={
            "client": "Acme Robotics",
            "start": "09:00",
            "end": "12:00",
            "project": "billing-api",
            "tracker_id": "ACME-42",
        },
    )
    with session() as db:
        v = timetrack.day(db, "Acme Robotics", d)
        assert v["minutes"] == 150, "3h less the half hour marked not billable"
        row = next(r for r in v["rows"] if r["kind"] == "entry")
        assert [
            (a.astimezone(tz).strftime("%H:%M"), b.astimezone(tz).strftime("%H:%M"))
            for a, b in row["skips"]
        ] == [("10:30", "11:00")]
        out = timetrack.for_session(v)
        assert out["rows"][0]["skips_not_billable"] == ["10:30-11:00"]
    page = board.get(f"/time/{d.isoformat()}?client=Acme Robotics").text
    assert "leaves out" in page and "not billable" in page


def test_a_copy_of_the_tracker_keeps_its_minutes_over_an_earlier_not_billable_mark(s):
    tz = ZoneInfo(s.timezone)
    d = datetime.now(tz).date()
    t0 = datetime.combine(d, datetime.min.time(), tzinfo=tz) + timedelta(hours=9)
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics")
        timetrack.exclude(db, "Acme Robotics", t0, t0 + timedelta(minutes=30), "errand")
    with session() as db:
        timetrack.add_entry(db, "billing-api", t0, t0 + timedelta(hours=1), "ACME-42", exact=True)
    with session() as db:
        assert timetrack.day(db, "Acme Robotics", d)["minutes"] == 60


def test_a_correction_says_when_it_bills_more_than_was_worked(s, board):
    tz = ZoneInfo(s.timezone)
    d = datetime.now(tz).date()
    t0 = datetime.combine(d, datetime.min.time(), tzinfo=tz) + timedelta(hours=9)
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        db.query(ActivityEvent).delete()
        for minutes in range(0, 100, 20):  # worked 9:00 to 10:40
            for kind, at in (("prompt", minutes), ("stop", minutes + 20)):
                timetrack.record(
                    db,
                    dir="billing-api",
                    branch="acme-42-retries",
                    session_id="s1",
                    event=kind,
                    at=t0 + timedelta(minutes=at),
                )
    with session() as db:
        assert timetrack.day(db, "Acme Robotics", d)["exact_minutes"] == 100
    r = board.post(
        f"/time/{d.isoformat()}/entries",
        data={
            "client": "Acme Robotics",
            "start": "09:00",
            "end": "12:00",
            "project": "billing-api",
            "tracker_id": "ACME-42",
        },
    )
    assert "It bills 3h 00m; 1h 40m was worked inside it." in r.text
    with session() as db:
        v = timetrack.day(db, "Acme Robotics", d)
        assert v["minutes"] == 180, "it still bills what was entered: saying so is all it does"
        assert timetrack.for_session(v)["rows"][0]["worked_inside"] == 100
    assert (
        "1h 40m worked inside it" in board.get(f"/time/{d.isoformat()}?client=Acme Robotics").text
    )
    with session() as db:  # a correction that bills what was worked says nothing
        t = timetrack.add_entry(db, "billing-api", t0, t0 + timedelta(minutes=100), "ACME-42")
        c = timetrack.correction_check(db, t)
        assert c["worked_inside"] is None and timetrack.correction_note(c) == ""
    with session() as db:  # nor does a meeting entered where nothing was computed
        t = timetrack.add_entry(db, "billing-api", t0 + timedelta(hours=5), t0 + timedelta(hours=6))
        assert timetrack.correction_check(db, t)["worked_inside"] is None


def test_overlapping_hand_entries_count_each_minute_once(s):
    tz = ZoneInfo(s.timezone)
    d = datetime.now(tz).date()

    def at(h, m):
        return datetime.combine(d, datetime.min.time(), tzinfo=tz).replace(hour=h, minute=m)

    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics")
    for note in ("call", "meeting", "meeting again"):
        with session() as db:
            timetrack.add_entry(db, "billing-api", at(14, 30), at(15, 20), note=note)
    with session() as db:
        timetrack.add_entry(db, "billing-api", at(14, 5), at(15, 50), note="the whole meeting")
    with session() as db:
        v = timetrack.day(db, "Acme Robotics", d)
        assert v["minutes"] == 105 and [r["note"] for r in v["rows"]] == ["the whole meeting"]
    with session() as db:  # a later, shorter correction inside it splits the earlier one
        timetrack.add_entry(db, "billing-api", at(14, 40), at(14, 50), "ABC-1", note="side task")
    with session() as db:
        v = timetrack.day(db, "Acme Robotics", d)
        assert v["minutes"] == 105
        assert [(r["start"].astimezone(tz).strftime("%H:%M"), r["note"]) for r in v["rows"]] == [
            ("14:00", "the whole meeting"),
            ("14:45", "side task"),
            ("15:00", "the whole meeting"),
        ]


def test_a_session_can_remove_a_correction_or_drop_a_proposal(s):
    tz = ZoneInfo(s.timezone)
    d = (datetime.now(tz) - timedelta(days=1)).date()
    t0 = datetime.combine(d, datetime.min.time(), tzinfo=tz).replace(hour=9)
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics")
        e = timetrack.add_entry(db, "billing-api", t0, t0 + timedelta(minutes=30), note="meeting")
        p = timetrack.propose(db, "billing-api", t0, t0 + timedelta(minutes=10), note="call")
        db.flush()
        eid, pid = e.id, p.id
    with session() as db:
        out = timetrack.for_session(timetrack.day(db, "Acme Robotics", d))
        assert [r["id"] for r in out["rows"]] == [eid]
        assert [x["id"] for x in out["proposals"]] == [pid]
        timetrack.remove(db, pid, source="mcp")
        timetrack.remove(db, eid, source="mcp")
        with pytest.raises(service.WriteRefused, match="No time entry"):
            timetrack.remove(db, 999, source="mcp")
    with session() as db:
        v = timetrack.day(db, "Acme Robotics", d)
        assert v["minutes"] == 0 and v["proposals"] == []


def test_times_are_stored_and_read_back_as_utc(s):
    tz = ZoneInfo(s.timezone)
    local = datetime.now(tz).replace(hour=9, minute=0, second=0, microsecond=0) - timedelta(days=1)
    with session() as db:
        service.add_project(db, "billing-api")
        e = timetrack.add_entry(db, "billing-api", local, local + timedelta(minutes=30))
        db.flush()
        eid = e.id
    with session() as db:
        from ledger.models import TimeEntry

        back = db.get(TimeEntry, eid)
        assert back.start.tzinfo is not None and back.start.utcoffset() == timedelta(0)
        assert back.start == local


def test_the_rounding_step_is_a_setting(s, monkeypatch):
    tz = ZoneInfo(s.timezone)
    d = (datetime.now(tz) - timedelta(days=1)).date()
    t0 = datetime.combine(d, datetime.min.time(), tzinfo=tz).replace(hour=9)
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics")
        timetrack.add_entry(db, "billing-api", t0, t0 + timedelta(minutes=20))
    monkeypatch.setattr(s, "round_minutes", 6)
    monkeypatch.setattr(s, "join_gap_minutes", 6)
    with session() as db:
        assert timetrack.day(db, "Acme Robotics", d)["minutes"] == 18


def test_the_today_view_shows_now_next_time_and_what_needs_you(s, board):
    tz = ZoneInfo(s.timezone)
    d = datetime.now(tz).date()
    t0 = datetime.combine(d, datetime.min.time(), tzinfo=tz).replace(hour=0, minute=5)
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        service.add_project(db, "data-pipeline", client="Globex")
        work.record(
            db,
            "billing-api",
            tracker_id="ABC-1",
            state="in progress",
            source="x",
            title="Install packages",
        )
        work.record(db, "data-pipeline", tracker_id="GLX-9", state="blocked", source="x")
        timetrack.add_entry(db, "billing-api", t0, t0 + timedelta(minutes=45), "ABC-1")
    page = board.get("/?client=Acme Robotics").text
    assert "Install packages" in page and "45m" in page and "Today so far" in page
    assert "Next" in page and "location.reload()" in page and "GLX-9" not in page
    globex = board.get("/?client=globex").text
    assert (
        "GLX-9" in globex
        and "ABC-1" not in globex
        and "<strong>Blocked: GLX-9.</strong> Blocked since " in globex
    )


def test_now_shows_what_was_last_worked_on_and_says_just_started(board):
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        work.record(
            db,
            "billing-api",
            tracker_id="ABC-4",
            state="in progress",
            source="x",
            title="Webhook retries",
        )
        timetrack.record(
            db,
            dir="billing-api",
            branch="feature/abc-4-x",
            session_id="s",
            event="prompt",
            at=datetime.now(UTC) - timedelta(days=2),
        )
    page = board.get("/").text
    assert "Last worked on" in page and "Webhook retries" in page
    with session() as db:
        timetrack.record(
            db, dir="billing-api", branch="feature/abc-4-x", session_id="s", event="prompt"
        )
    page = board.get("/").text
    assert "just started" in page and "0m on it today" not in page


def test_the_hourly_event_cap_holds(s, monkeypatch):
    monkeypatch.setattr(s, "events_per_hour", 1)
    with session() as db:
        timetrack.record(db, dir="x", branch="", session_id="s", event="prompt")
    with session() as db, pytest.raises(service.WriteRefused, match="Too many"):
        timetrack.record(db, dir="x", branch="", session_id="s", event="stop")


def test_possible_time_and_settling_a_day_before_it_is_entered(s, board):
    """Quick prompts with long gaps (Monday morning) become possible time to keep or drop; time
    without a ticket says which branch it came from; a day isn't marked entered until it's
    settled, unless the user says to enter it as it is."""
    tz = ZoneInfo(s.timezone)
    d = (datetime.now(tz) - timedelta(days=2)).date()

    def at(h, m):
        return datetime(d.year, d.month, d.day, h, m, tzinfo=tz)

    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        for h, m in [(10, 38), (11, 5), (11, 48), (12, 10), (12, 13)]:
            for ev, dt in (("prompt", at(h, m)), ("stop", at(h, m) + timedelta(seconds=50))):
                timetrack.record(
                    db,
                    dir="billing-api",
                    branch="feature/abc-12-x",
                    session_id="s1",
                    event=ev,
                    at=dt,
                )
        # An evening on `dev`: counted, but without a ticket.
        for i in range(0, 60, 5):
            for ev, dt in (("prompt", at(18, i)), ("stop", at(18, i) + timedelta(minutes=4))):
                timetrack.record(
                    db, dir="billing-api", branch="dev", session_id="s2", event=ev, at=dt
                )
        view = timetrack.day(db, "Acme Robotics", d)
        assert [(p["start"], p["end"], p["tracker_id"]) for p in view["possible"]] == [
            (at(10, 30), at(12, 15), "ABC-12")
        ]
        untagged = [r for r in view["rows"] if not r["tracker_id"]]
        assert untagged and untagged[0]["branch"] == "dev"
        out = timetrack.for_session(view)
        assert out["to_settle"] == {"possible": 1, "without_ticket": 1, "proposals": 0}
        assert out["without_ticket"][0]["branch"] == "dev"
        with pytest.raises(service.WriteRefused, match="1 possible, 1 without ticket"):
            timetrack.mark_entered(db, "Acme Robotics", d, source="mcp")
        pid = view["possible"][0]["id"]

    page = board.get(f"/time/{d.isoformat()}?client=Acme Robotics").text
    assert "Possible time" in page and "5 prompts" in page and "<code>dev</code>" in page
    r = board.post(
        f"/time/{d.isoformat()}/possible",
        data={"client": "Acme Robotics", "id": pid, "action": "keep", "tracker_id": ""},
        follow_redirects=False,
    )
    assert r.status_code == 303
    with session() as db:
        view = timetrack.day(db, "Acme Robotics", d)
        assert not view["possible"]
        kept = [r for r in view["rows"] if r["kind"] == "entry"]
        assert kept and kept[0]["tracker_id"] == "ABC-12" and kept[0]["minutes"] == 105
        # Entered as it is, when the user says so: the untagged evening is still there.
        with pytest.raises(service.WriteRefused, match="without ticket"):
            timetrack.mark_entered(db, "Acme Robotics", d, source="mcp")
        assert timetrack.mark_entered(db, "Acme Robotics", d, source="mcp", settled=True)


def test_dropped_possible_time_stays_dropped(s):
    tz = ZoneInfo(s.timezone)
    d = (datetime.now(tz) - timedelta(days=2)).date()
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        for m in (0, 25, 50):
            t = datetime(d.year, d.month, d.day, 9, m, tzinfo=tz)
            timetrack.record(db, dir="billing-api", branch="", session_id="s", event="prompt", at=t)
            timetrack.record(
                db,
                dir="billing-api",
                branch="",
                session_id="s",
                event="stop",
                at=t + timedelta(seconds=40),
            )
        (p,) = timetrack.day(db, "Acme Robotics", d)["possible"]
        assert timetrack.settle_possible(db, "Acme Robotics", d, p["id"], keep=False) == "dropped"
        assert timetrack.day(db, "Acme Robotics", d)["possible"] == []
        # An id says what it covers, so it works after a reload; only a made-up one is refused.
        with pytest.raises(service.WriteRefused, match="isn't possible time"):
            timetrack.settle_possible(db, "Acme Robotics", d, "not-an-id", keep=True)


def test_adding_a_project_claims_time_already_in_its_folders(s):
    """Sessions ran before the project existed: their time waited under "folders not matched".
    Adding the project (or its folder) moves that time to it, with no Assign click."""
    t = datetime.now(UTC) - timedelta(hours=2)
    with session() as db:
        timetrack.record(db, dir="billing-api", branch="", session_id="s", event="prompt", at=t)
        timetrack.record(db, dir="tools", branch="", session_id="s2", event="prompt", at=t)
        p = service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        db.flush()
        assert {e.dir: e.project_id for e in db.query(ActivityEvent)} == {
            "billing-api": p.id,
            "tools": None,
        }
        service.update_project(db, "billing-api", source="board", dirs=["billing-api", "tools"])
        db.flush()
        assert {e.project_id for e in db.query(ActivityEvent)} == {p.id}


def test_rounding_edges_are_not_possible_time_and_untagged_totals_say_what_they_are(s):
    """A long session that starts at 9:10 bills from 9:15; the 9:00-9:15 edge isn't uncounted
    work. And a no-ticket total names each part: a meeting's note and the branch."""
    tz = ZoneInfo(s.timezone)
    d = (datetime.now(tz) - timedelta(days=2)).date()

    def at(h, m):
        return datetime(d.year, d.month, d.day, h, m, tzinfo=tz)

    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        for i in range(0, 150, 9):
            t = at(9, 10) + timedelta(minutes=i)
            for ev, dt in (("prompt", t), ("stop", t + timedelta(minutes=4))):
                timetrack.record(
                    db,
                    dir="billing-api",
                    branch="feature/abc-12-x",
                    session_id="s",
                    event=ev,
                    at=dt,
                )
        for i in range(0, 40, 9):
            t = at(18, 0) + timedelta(minutes=i)
            for ev, dt in (("prompt", t), ("stop", t + timedelta(minutes=4))):
                timetrack.record(
                    db, dir="billing-api", branch="dev", session_id="s2", event=ev, at=dt
                )
        timetrack.add_entry(db, "billing-api", at(12, 30), at(13, 0), note="Planning call")
        view = timetrack.day(db, "Acme Robotics", d)
        assert view["possible"] == []
        assert view["untracked"]["billing-api"] == "Planning call, on dev"


def test_each_client_has_its_own_time_tracker(s, board):
    """#15: any tracker, not only Toggl: its name in the labels, where the time goes, the
    tracker's project names and each entry's description, all returned to the session."""
    from typer.testing import CliRunner

    from ledger import tracker, work
    from ledger.cli import app as cli

    tz = ZoneInfo(s.timezone)
    d = (datetime.now(tz) - timedelta(days=1)).date()
    t0 = datetime.combine(d, datetime.min.time(), tzinfo=tz).replace(hour=9)
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        work.record(
            db,
            "billing-api",
            tracker_id="ACME-1",
            state="started",
            source="mcp",
            title="Retry webhooks",
        )
        timetrack.add_entry(db, "billing-api", t0, t0 + timedelta(hours=1), "ACME-1")
    r = board.post(
        "/clients/tracker",
        data={
            "client": "Acme Robotics",
            "name": "Harvest",
            "where": "Acme's Harvest account",
            "description": "{ticket}: {title}",
            "projects": "billing-api = Billing platform",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303 and "Saved" in r.headers["location"]
    page = board.get(f"/time/{d.isoformat()}?client=Acme Robotics").text
    assert "Not in Harvest yet" in page and "Toggl" not in page
    with session() as db:
        view = timetrack.day(db, "Acme Robotics", d)
        out = timetrack.for_session(view, work.titles(db, [p.id for p in view["projects"]]))
        assert out["tracker"] == {"name": "Harvest", "where": "Acme's Harvest account"}
        row = out["rows"][0]
        assert row["tracker_project"] == "Billing platform"
        assert row["description"] == "ACME-1: Retry webhooks"
        with pytest.raises(service.WriteRefused, match="needs at least one"):
            tracker.save(db, "Acme Robotics", description="just words")
    shown = CliRunner().invoke(cli, ["client", "tracker", "Acme Robotics"]).output
    assert "Harvest" in shown and "billing-api = Billing platform" in shown
    r = CliRunner().invoke(cli, ["client", "tracker", "Acme Robotics", "--name", "Jira Tempo"])
    assert r.exit_code == 0 and "Jira Tempo" in r.output


def test_an_automated_session_can_switch_the_activity_hook_off(tmp_path):
    """LEDGER_NO_ACTIVITY=1 (e.g. a scheduled session writing the standup): the hooks send
    nothing, and Codex's Stop hook still answers with JSON."""
    import json
    import subprocess

    from ledger.sources import claude_code, codex

    for name, module in (("claude", claude_code), ("codex", codex)):
        hook = tmp_path / f"{name}.sh"
        hook.write_text(module.hook_script())
        hook.chmod(0o755)
        for event, want in (("UserPromptSubmit", ""), ("Stop", "{}" if name == "codex" else "")):
            r = subprocess.run(
                [str(hook)],
                input=json.dumps({"hook_event_name": event, "cwd": "/x", "session_id": "s"}),
                capture_output=True,
                text=True,
                timeout=10,
                env={"PATH": "/usr/bin:/bin", "LEDGER_NO_ACTIVITY": "1"},
            )
            assert r.returncode == 0 and r.stdout.strip() == want, (name, event, r.stdout)


def test_replies_to_automation_are_not_the_persons_turn(tmp_path):
    """A long-running session gets notifications (a background task finished, another session
    wrote): what it does then isn't a reply to the person's last prompt, so it doesn't stretch
    that turn across the night."""
    import json
    import subprocess
    import sys

    from ledger.sources import claude_code

    def msg(at, kind, text="", **extra):
        d = {"timestamp": at, "cwd": "/w/billing-api", "gitBranch": "main", "sessionId": "s1"}
        if kind == "assistant":
            d |= {"type": "assistant", "message": {"content": [{"type": "text", "text": "ok"}]}}
        else:
            d |= {"type": "user", "message": {"content": text}, **extra}
        return json.dumps(d)

    lines = [
        msg("2026-11-30T06:45:00Z", "user", "fix the flaky test", origin={"kind": "human"}),
        msg("2026-11-30T06:50:00Z", "assistant"),
        msg(
            "2026-11-30T10:00:00Z",
            "user",
            "<task-notification>done</task-notification>",
            origin={"kind": "task-notification"},
        ),
        msg("2026-11-30T10:01:00Z", "assistant"),
        msg("2026-11-30T14:00:00Z", "user", "<task-notification>ci passed</task-notification>"),
        msg("2026-11-30T14:02:00Z", "assistant"),
        msg(
            "2026-11-30T15:00:00Z",
            "user",
            "<artifact-content-authored-by-others/> The summarized conversation included ...",
        ),
        msg("2026-11-30T15:01:00Z", "assistant"),
        msg("2026-11-30T21:00:00Z", "user", "ship it", origin={"kind": "human"}),
        msg("2026-11-30T21:05:00Z", "assistant"),
    ]
    transcript = tmp_path / "s1.jsonl"
    transcript.write_text("\n".join(lines) + "\n")
    script = tmp_path / "imp.py"
    script.write_text(claude_code.import_script())
    probe = (
        "import importlib.util, json, sys\n"
        f"spec = importlib.util.spec_from_file_location('imp', {str(script)!r})\n"
        "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
        f"print(json.dumps([(e['event'], e['at']) for e in m.events({str(transcript)!r}, '')]))\n"
    )
    out = json.loads(
        subprocess.run(
            [sys.executable, "-c", probe], capture_output=True, text=True, check=True
        ).stdout
    )
    assert out == [
        ["prompt", "2026-11-30T06:45:00Z"],
        ["stop", "2026-11-30T06:50:00Z"],
        ["prompt", "2026-11-30T21:00:00Z"],
        ["stop", "2026-11-30T21:05:00Z"],
    ]


def test_one_reply_counts_at_most_its_limit():
    """A turn left waiting overnight (say, on a permission prompt) isn't a day's work."""
    from datetime import UTC, datetime, timedelta

    from ledger import rules

    t = datetime(2026, 11, 30, 1, 0, tzinfo=UTC)
    key = (1, None)
    blocks = rules.time_blocks(
        [(t, "prompt", key), (t + timedelta(hours=14), "stop", key)],
        t - timedelta(hours=1),
        t + timedelta(days=1),
    )
    assert [(b.start, b.end) for b in blocks] == [(t, t + rules.MAX_REPLY)]


def test_a_day_entered_under_the_old_rounding_stays_as_entered(s, monkeypatch):
    """Changing how time rounds isn't a change of work: a day already in the tracker keeps the
    rounding it was entered with, so it doesn't show as changed."""
    from ledger import tracker

    tz = ZoneInfo(s.timezone)
    d = (datetime.now(tz) - timedelta(days=2)).date()
    t = datetime.combine(d, datetime.min.time(), tzinfo=tz).replace(hour=9)
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        tracker.save(db, "Acme Robotics", name="Harvest", round_mode="each")
        for i in range(7):  # seven 9-minute stretches: 105 minutes each on its own, 60 fairly
            a = t + timedelta(hours=i)
            timetrack.record(
                db,
                dir="billing-api",
                branch="feature/abc-1",
                session_id=f"s{i}",
                event="UserPromptSubmit",
                at=a,
            )
            timetrack.record(
                db,
                dir="billing-api",
                branch="feature/abc-1",
                session_id=f"s{i}",
                event="Stop",
                at=a + timedelta(minutes=9),
            )
        db.commit()
        assert timetrack.day(db, "Acme Robotics", d)["minutes"] == 105
        timetrack.mark_entered(db, "Acme Robotics", d, source="test", settled=True)
        db.commit()
        tracker.save(db, "Acme Robotics", round_mode="nearest")
        db.commit()
        v = timetrack.day(db, "Acme Robotics", d)
        assert v["minutes"] == 105 and not v["entered"]["changed"] and v["round_mode"] == "each"
        other = d - timedelta(days=1)  # a day not yet entered rounds fairly
        a = datetime.combine(other, datetime.min.time(), tzinfo=tz).replace(hour=9)
        for i in range(7):
            timetrack.record(
                db,
                dir="billing-api",
                branch="feature/abc-1",
                session_id=f"o{i}",
                event="UserPromptSubmit",
                at=a + timedelta(hours=i),
            )
            timetrack.record(
                db,
                dir="billing-api",
                branch="feature/abc-1",
                session_id=f"o{i}",
                event="Stop",
                at=a + timedelta(hours=i, minutes=9),
            )
        db.commit()
        assert timetrack.day(db, "Acme Robotics", other)["minutes"] == 60


def test_carry_keeps_a_week_within_one_step(s):
    """Five days of 67 minutes: each alone bills 60 (25 minutes lost by Friday); carried through
    the week, the week bills within one step of its exact 335 minutes."""
    from ledger import tracker

    tz = ZoneInfo(s.timezone)
    today = datetime.now(tz).date()
    monday = today - timedelta(days=today.weekday() + 7)
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        tracker.save(db, "Acme Robotics", name="Harvest", round_mode="nearest")
        for i in range(5):
            a = datetime.combine(monday + timedelta(days=i), datetime.min.time(), tzinfo=tz)
            a = a.replace(hour=9)
            for j, (start, mins) in enumerate(((0, 40), (120, 27))):
                b = a + timedelta(minutes=start)
                sid = f"d{i}-{j}"
                timetrack.record(
                    db,
                    dir="billing-api",
                    branch="feature/abc-1",
                    session_id=sid,
                    event="UserPromptSubmit",
                    at=b,
                )
                timetrack.record(
                    db,
                    dir="billing-api",
                    branch="feature/abc-1",
                    session_id=sid,
                    event="Stop",
                    at=b + timedelta(minutes=mins),
                )
        db.commit()
        plain = timetrack.week(db, "Acme Robotics", monday)["minutes"]
        tracker.save(db, "Acme Robotics", round_carry=True)
        db.commit()
        carried = timetrack.week(db, "Acme Robotics", monday)["minutes"]
    assert plain == 300
    assert abs(carried - 335) <= 7.5 and carried == 330


def test_an_entered_day_keeps_the_trackers_copy_and_ledgers_record(s, board):
    """Copied from the tracker: the tracker's entries are what was billed, shown first; Ledger's
    own record stays as evidence and never shows the day as changed; time Ledger wasn't sure
    about is kept as not billed, out of the to-do list."""
    from ledger import tracker

    tz = ZoneInfo(s.timezone)
    d = (datetime.now(tz) - timedelta(days=3)).date()
    t = datetime.combine(d, datetime.min.time(), tzinfo=tz).replace(hour=9)
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        tracker.save(db, "Acme Robotics", name="Harvest")
        timetrack.record(
            db,
            dir="billing-api",
            branch="feature/abc-1",
            session_id="s",
            event="UserPromptSubmit",
            at=t,
        )
        timetrack.record(
            db,
            dir="billing-api",
            branch="feature/abc-1",
            session_id="s",
            event="Stop",
            at=t + timedelta(minutes=60),
        )
        db.commit()
        entries = [
            {
                "start": t.isoformat(),
                "end": (t + timedelta(minutes=73)).isoformat(),
                "project": "Billing",
                "description": "ABC-1 Retry webhooks",
            },
            {
                "start": (t + timedelta(hours=2)).isoformat(),
                "end": (t + timedelta(hours=2, minutes=45)).isoformat(),
                "project": "Meetings",
                "description": "Planning",
            },
        ]
        timetrack.mark_entered(db, "Acme Robotics", d, source="test", entries=entries)
        db.commit()
        v = timetrack.day(db, "Acme Robotics", d)
        assert v["minutes"] == 60, "Ledger's own record is unchanged"
        assert v["entered"]["minutes"] == 118 and v["entered"]["from_tracker"]
        assert not v["entered"]["changed"]
        assert [e["description"] for e in v["entered"]["entries"]] == [
            "ABC-1 Retry webhooks",
            "Planning",
        ]
        w = timetrack.week(db, "Acme Robotics", d)
        day = next(x for x in w["days"] if x["day"] == d)
        assert (day["minutes"], day["ledger_minutes"]) == (118, 60)
        with pytest.raises(service.WriteRefused):
            timetrack.mark_entered(
                db, "Acme Robotics", d, source="test", entries=[{"start": "09:00", "end": "10:00"}]
            )
    page = board.get(f"/time/{d}?client=Acme+Robotics").text
    assert "In Harvest" in page and "Ledger's record" in page and "Planning" in page


def test_not_billed_on_an_entered_day_is_kept_out_of_the_way():
    view = {"rows": [], "possible": [{"id": "x"}], "proposals": []}
    assert timetrack.to_settle(view)["possible"] == 1
    entered = {**view, "possible": [], "not_billed": [{"id": "x"}]}
    assert timetrack.to_settle(entered)["possible"] == 0


def test_entering_a_day_by_hand_from_the_board(s, board):
    """No session and no browser automation: the day's rows are ready to copy, Mark as entered
    remembers it, and a tip says a session could do it (until the client says one does)."""
    from ledger import tracker

    tz = ZoneInfo(s.timezone)
    d = (datetime.now(tz) - timedelta(days=1)).date()
    t = datetime.combine(d, datetime.min.time(), tzinfo=tz).replace(hour=9)
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        tracker.save(
            db, "Acme Robotics", name="Company timesheet", projects={"billing-api": "Billing"}
        )
        timetrack.record(
            db,
            dir="billing-api",
            branch="feature/abc-1",
            session_id="s",
            event="UserPromptSubmit",
            at=t,
        )
        timetrack.record(
            db,
            dir="billing-api",
            branch="feature/abc-1",
            session_id="s",
            event="Stop",
            at=t + timedelta(minutes=60),
        )
        db.commit()
    page = board.get(f"/time/{d}?client=Acme+Robotics").text
    assert "Enter in Company timesheet" in page and "Billing  ABC-1" in page
    assert 'data-copy="enter-rows"' in page and "Tip: a coding session can enter this" in page
    r = board.post(f"/time/{d}/entered", data={"client": "Acme Robotics"}, follow_redirects=False)
    assert r.status_code == 303 and "Marked+as+entered" in r.headers["location"]
    page = board.get(f"/time/{d}?client=Acme+Robotics").text
    assert "Enter in Company timesheet" not in page and "In Company timesheet" in page
    with session() as db:
        tracker.save(db, "Acme Robotics", entry="session")
        db.commit()
        assert tracker.get(db, "Acme Robotics")["entry"] == "session"
        with pytest.raises(service.WriteRefused):
            tracker.save(db, "Acme Robotics", entry="fax")


def test_the_hook_ignores_messages_from_automation(s, tmp_path, monkeypatch):
    """A message from another session (or a finished background task) arriving in a session
    isn't the person working, and neither is the reply to it: the live hook sends neither."""
    import json
    import os
    import subprocess
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from ledger.sources import claude_code

    got = []

    class Catch(BaseHTTPRequestHandler):
        def do_POST(self):
            got.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), Catch)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(s, "board_url", f"http://127.0.0.1:{server.server_port}")
    hook = tmp_path / "hook.sh"
    hook.write_text(claude_code.hook_script())
    hook.chmod(0o755)
    (tmp_path / "token").write_text("t")
    transcript = tmp_path / "s.jsonl"
    env = {
        "PATH": os.environ["PATH"],
        "LEDGER_TOKEN_FILE": str(tmp_path / "token"),
        "HOME": str(tmp_path),
    }

    def fire(event, prompt="", last_user=None):
        if last_user is not None:
            with transcript.open("a") as f:
                f.write(json.dumps(last_user) + "\n")
        body = {
            "hook_event_name": event,
            "cwd": str(tmp_path),
            "session_id": "s1",
            "transcript_path": str(transcript),
            "prompt": prompt,
        }
        subprocess.run([str(hook)], input=json.dumps(body), text=True, env=env, timeout=10)
        time.sleep(1.5)  # the hook works in the background; let it read before the next event

    you = {"type": "user", "origin": {"kind": "human"}, "message": {"content": "fix it"}}
    peer = {
        "type": "user",
        "isMeta": True,
        "origin": {"kind": "peer"},
        "message": {"content": "Another Claude session sent a message: hi"},
    }
    fire("UserPromptSubmit", "fix it", you)
    fire("Stop")
    fire("UserPromptSubmit", "Another Claude session sent a message: hi", peer)
    fire("Stop")
    fire("UserPromptSubmit", "<task-notification>done</task-notification>")
    deadline = time.time() + 8
    while len(got) < 2 and time.time() < deadline:
        time.sleep(0.1)
    time.sleep(1)
    server.shutdown()
    assert [g["event"] for g in got] == ["UserPromptSubmit", "Stop"], got


def test_sessions_can_read_every_clients_time_together(s):
    """`time_day` and `time_week` take client "all": every client's time, with each client's
    total; read only, since a day goes into each client's own tracker."""
    from ledger import mcpserver

    with session() as db:
        service.add_project(db, "api", client="Acme Robotics", dirs=["api"])
        service.add_project(db, "etl", client="Globex", dirs=["etl"])
        assert mcpserver._client_or_all(db, "all") == timetrack.ALL
        assert mcpserver._client_or_all(db, "All clients") == timetrack.ALL
        assert mcpserver._client_or_all(db, "globex") == "Globex"
        with pytest.raises(service.WriteRefused):
            timetrack.mark_entered(db, timetrack.ALL, datetime.now().date(), source="test")


def test_carry_works_from_what_was_billed(s):
    """Carry passes on exact minus what was actually billed: a day entered counts what went into
    the tracker, and a day copied from the tracker (with meetings Ledger never saw) doesn't spill
    its difference into the next day."""
    from ledger import tracker

    tz = ZoneInfo(s.timezone)
    today = datetime.now(tz).date()
    monday = today - timedelta(days=today.weekday() + 7)

    def work(day, minutes, sid):
        a = datetime.combine(day, datetime.min.time(), tzinfo=tz).replace(hour=9)
        for j, (off, m) in enumerate(((0, minutes // 2), (180, minutes - minutes // 2))):
            b = a + timedelta(minutes=off)
            timetrack.record(
                db,
                dir="billing-api",
                branch="feature/abc-1",
                session_id=f"{sid}{j}",
                event="UserPromptSubmit",
                at=b,
            )
            timetrack.record(
                db,
                dir="billing-api",
                branch="feature/abc-1",
                session_id=f"{sid}{j}",
                event="Stop",
                at=b + timedelta(minutes=m),
            )

    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        tracker.save(db, "Acme Robotics", name="Harvest", round_mode="nearest", round_carry=True)
        work(monday, 150, "m")
        work(monday + timedelta(days=1), 67, "t")
        db.commit()
        # Monday copied from the tracker as 11h 40m (meetings Ledger never saw).
        a = datetime.combine(monday, datetime.min.time(), tzinfo=tz).replace(hour=8)
        timetrack.mark_entered(
            db,
            "Acme Robotics",
            monday,
            source="test",
            entries=[
                {
                    "start": a.isoformat(),
                    "end": (a + timedelta(minutes=700)).isoformat(),
                    "project": "Billing",
                    "description": "Planning and build",
                }
            ],
        )
        db.commit()
        tue = timetrack.day(db, "Acme Robotics", monday + timedelta(days=1))
        assert tue["minutes"] == 60, "nothing carried from the copied day"
        mon = timetrack.day(db, "Acme Robotics", monday)
        assert mon["minutes"] == 150 and not mon["entered"]["changed"]


def _session_burst(
    db, d, tz, minutes, *, project_dir="billing-api", branch="feature/abc-7-retries"
):
    """Prompts and replies at 9:00 + each of `minutes`, each recorded twice (the live hook and
    the import record the same one a moment apart)."""
    for m in minutes:
        t = datetime(d.year, d.month, d.day, 9, 0, tzinfo=tz) + timedelta(minutes=m)
        for lag in (timedelta(0), timedelta(milliseconds=300)):
            timetrack.record(
                db, dir=project_dir, branch=branch, session_id="s", event="prompt", at=t + lag
            )
            timetrack.record(
                db,
                dir=project_dir,
                branch=branch,
                session_id="s",
                event="stop",
                at=t + timedelta(seconds=40) + lag,
            )


def test_each_prompt_counts_once_and_rows_say_when_they_were_worked(s):
    """The live hook and the import record the same prompt a moment apart: it's one prompt.
    A billed row on whole steps says when its minutes really fell, and that its ticket came
    from the branch."""
    tz = ZoneInfo(s.timezone)
    d = (datetime.now(tz) - timedelta(days=2)).date()
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        _session_burst(db, d, tz, [50, 53, 56, 59, 62, 65])  # 9:50 to 10:05
        db.commit()
        v = timetrack.day(db, "Acme Robotics", d)
        (r,) = v["rows"]
        assert r["minutes"] == 15 and r["ticket_from"] == "branch"
        assert r["worked_start"].astimezone(tz).strftime("%H:%M") == "09:50"
        assert r["worked_end"].astimezone(tz).strftime("%H:%M") == "10:05"
        out = timetrack.for_session(v)["rows"][0]
        assert out["worked"] == "09:50-10:05" and out["ticket_from"] == "branch"

    class E:
        def __init__(self, sec):
            self.session_id, self.event, self.at = "s", "prompt", datetime(2026, 1, 1, 9, 0, sec)

    assert len(timetrack.unique_events([E(0), E(1), E(30)])) == 2


def test_possible_time_has_evidence_and_a_drop_survives_changes_around_it(s):
    """A possible block says what to decide from (activity before and after, how long it was
    quiet, its own prompts), and once dropped it stays dropped even when counted time around it
    changes and the block would be cut differently."""
    tz = ZoneInfo(s.timezone)
    d = (datetime.now(tz) - timedelta(days=2)).date()
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        _session_burst(db, d, tz, [0, 25, 50])
        db.commit()
        (p,) = timetrack.day(db, "Acme Robotics", d)["possible"]
        assert p["prompts"] >= 1 and p["quiet_minutes"] >= 20 and p["before"]
        ev = timetrack.for_session(timetrack.day(db, "Acme Robotics", d))["possible"][0]
        assert ev["last_activity_before"] and ev["quiet_minutes"] == p["quiet_minutes"]
        assert timetrack.settle_possible(db, "Acme Robotics", d, p["id"], keep=False) == "dropped"
        # Counted time changes next to it: what was dropped doesn't come back in a new shape.
        nine = datetime(d.year, d.month, d.day, 9, 0, tzinfo=tz)
        timetrack.add_entry(db, "billing-api", nine, nine + timedelta(minutes=15), "ABC-7")
        db.commit()
        assert timetrack.day(db, "Acme Robotics", d)["possible"] == []


def test_settle_day_applies_every_answer_or_none(s):
    """The day's check in one call: keep possible time, move a stretch to its ticket, mark one
    not billable. One bad decision and nothing is applied."""
    tz = ZoneInfo(s.timezone)
    d = (datetime.now(tz) - timedelta(days=2)).date()
    nine = datetime(d.year, d.month, d.day, 9, 0, tzinfo=tz)
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        _session_burst(db, d, tz, [0, 25, 50])
        db.commit()
        (p,) = timetrack.day(db, "Acme Robotics", d)["possible"]
    bad = [
        {"possible": p["id"], "keep": True},
        {"project": "no-such-project", "start": nine.isoformat(), "end": nine.isoformat()},
    ]
    with pytest.raises(service.WriteRefused, match="none were"), session() as db:
        timetrack.settle_day(db, "Acme Robotics", d, bad, source="test")
    with session() as db:
        assert len(timetrack.day(db, "Acme Robotics", d)["possible"]) == 1, "nothing applied"
        done = timetrack.settle_day(
            db,
            "Acme Robotics",
            d,
            [
                {"possible": p["id"], "keep": True, "ticket": "ABC-8"},
                {
                    "project": "billing-api",
                    "start": (nine + timedelta(hours=3)).isoformat(),
                    "end": (nine + timedelta(hours=3, minutes=15)).isoformat(),
                    "ticket": "ABC-9",
                },
                {
                    "start": (nine + timedelta(hours=4)).isoformat(),
                    "end": (nine + timedelta(hours=4, minutes=15)).isoformat(),
                    "not_billable": "Personal errand",
                },
            ],
            source="test",
        )
    assert done == {"kept": 1, "dropped": 0, "corrected": 1, "not_billable": 1}


def test_correct_time_tells_the_session_what_it_left_out(s, board):
    from test_web import _rpc

    tz = ZoneInfo(s.timezone)
    d = datetime.now(tz).date()
    t0 = datetime.combine(d, datetime.min.time(), tzinfo=tz) + timedelta(hours=9)
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics")
        _, tok = tokens.new(db, "session")
    args = {"client": "Acme Robotics", "reason": "errand"}
    args |= {"start": (t0 + timedelta(minutes=30)).isoformat()}
    args |= {"end": (t0 + timedelta(minutes=60)).isoformat()}

    def call(name, **a):
        r = _rpc(board, tok, "tools/call", {"name": name, "arguments": a}).json()
        return json.loads(r["result"]["content"][0]["text"])

    assert call("exclude_time", **args)["excluded"]
    out = call(
        "correct_time",
        project="billing-api",
        start=t0.isoformat(),
        end=(t0 + timedelta(hours=2)).isoformat(),
        tracker_id="ACME-42",
    )
    assert out["skips_not_billable"] == ["09:30-10:00"] and out["worked_inside_minutes"] is None
    assert out["note"] == "It leaves out 09:30-10:00, marked not billable."
    with session() as db:
        assert timetrack.day(db, "Acme Robotics", d)["minutes"] == 90


def test_times_without_a_timezone_are_refused_not_read_as_utc(s, board):
    """A bare 09:00 would be stored as 09:00 UTC, hours off local time (or fail comparing
    with stored times): every tool that writes time refuses it and saves nothing."""
    from test_web import _rpc

    tz = ZoneInfo(s.timezone)
    d = datetime.now(tz).date() - timedelta(days=1)
    nine, ten = f"{d.isoformat()}T09:00:00", f"{d.isoformat()}T10:00:00"
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics")
        _, tok = tokens.new(db, "session")

    def call(name, **a):
        r = _rpc(board, tok, "tools/call", {"name": name, "arguments": a}).json()
        return json.loads(r["result"]["content"][0]["text"])

    span = {"start": nine, "end": ten}
    calls = [
        ("correct_time", {"project": "billing-api", **span, "tracker_id": "ACME-42"}),
        ("exclude_time", {"client": "Acme Robotics", **span, "reason": "errand"}),
        ("record_time", {"project": "billing-api", **span}),
        *(
            (
                "settle_day",
                {"client": "Acme Robotics", "date": d.isoformat(), "decisions": [x]},
            )
            for x in (
                {"project": "billing-api", **span, "ticket": "ACME-42"},
                {**span, "not_billable": "errand"},
            )
        ),
    ]
    for name, args in calls:
        assert "need a timezone" in call(name, **args).get("error", ""), name
    with session() as db:
        assert db.scalars(select(TimeEntry)).all() == []
    aware = {k: datetime.fromisoformat(v).replace(tzinfo=tz).isoformat() for k, v in span.items()}
    assert call("exclude_time", client="Acme Robotics", **aware, reason="errand")["excluded"]


def _worked(db, t0, start_min, end_min, branch="acme-42-retries", every=8):
    """Prompts and replies from start_min to end_min after t0: one computed stretch."""
    m = start_min
    while m < end_min:
        for kind, at in (("prompt", m), ("stop", min(m + every, end_min))):
            timetrack.record(
                db,
                dir="billing-api",
                branch=branch,
                session_id="s1",
                event=kind,
                at=t0 + timedelta(minutes=at),
            )
        m += every


def test_a_few_minutes_left_by_a_correction_join_it_instead_of_rounding_up(s):
    """#76: 9:00-9:56 on ACME-42, the first 50 minutes moved to ACME-57. The 6 minutes left
    used to stand alone and take the day's spare step: 15 minutes billed to ACME-42."""
    tz = ZoneInfo(s.timezone)
    d = datetime.now(tz).date()
    t0 = datetime.combine(d, datetime.min.time(), tzinfo=tz) + timedelta(hours=9)
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        db.query(ActivityEvent).delete()
        _worked(db, t0, 0, 56)
    with session() as db:
        v = timetrack.day(db, "Acme Robotics", d)
        assert [(r["tracker_id"], r["minutes"]) for r in v["rows"]] == [("ACME-42", 60)]
        timetrack.add_entry(db, "billing-api", t0, t0 + timedelta(minutes=50), "ACME-57")
    with session() as db:
        v = timetrack.day(db, "Acme Robotics", d)
        assert [(r["tracker_id"], r["minutes"]) for r in v["rows"]] == [("ACME-57", 60)]
        assert v["exact_minutes"] == 56


def test_a_longer_leftover_stays_on_its_ticket(s):
    tz = ZoneInfo(s.timezone)
    d = datetime.now(tz).date()
    t0 = datetime.combine(d, datetime.min.time(), tzinfo=tz) + timedelta(hours=9)
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        db.query(ActivityEvent).delete()
        _worked(db, t0, 0, 60)
        timetrack.add_entry(db, "billing-api", t0, t0 + timedelta(minutes=30), "ACME-57")
    with session() as db:
        v = timetrack.day(db, "Acme Robotics", d)
        assert sorted((r["tracker_id"], r["minutes"]) for r in v["rows"]) == [
            ("ACME-42", 30),
            ("ACME-57", 30),
        ]


def test_short_work_next_to_a_meeting_it_wasnt_cut_from_stays_its_own(s):
    tz = ZoneInfo(s.timezone)
    d = datetime.now(tz).date()
    t0 = datetime.combine(d, datetime.min.time(), tzinfo=tz) + timedelta(hours=9)
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        db.query(ActivityEvent).delete()
        _worked(db, t0, -5, 0)  # a quick question just before the meeting
        timetrack.add_entry(db, "billing-api", t0, t0 + timedelta(hours=1), note="planning")
    with session() as db:
        v = timetrack.day(db, "Acme Robotics", d)
        assert v["exact_minutes"] == 65
        assert all(r["note"] == "planning" for r in v["rows"] if r["kind"] == "entry")
        entry = next(r for r in v["rows"] if r["kind"] == "entry")
        assert entry["worked_start"] == t0, "the meeting didn't take the question's minutes"


def test_a_copy_of_the_tracker_takes_no_leftover(s):
    tz = ZoneInfo(s.timezone)
    d = datetime.now(tz).date()
    t0 = datetime.combine(d, datetime.min.time(), tzinfo=tz) + timedelta(hours=9)
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        db.query(ActivityEvent).delete()
        _worked(db, t0, 0, 56)
        timetrack.add_entry(
            db, "billing-api", t0, t0 + timedelta(minutes=50), "ACME-57", exact=True
        )
    with session() as db:
        v = timetrack.day(db, "Acme Robotics", d)
        exact = next(r for r in v["rows"] if r.get("exact"))
        assert exact["minutes"] == 50


def test_correct_moves_the_minutes_worked_so_the_total_stays(s, board):
    """#77: 9:05-9:55 worked on ACME-42 is billed 9:00-9:45. Correcting it with those billed
    times left 9:45-9:55 behind and raised the day from 45 minutes to 60 with nothing added."""
    tz = ZoneInfo(s.timezone)
    d = datetime.now(tz).date() - timedelta(days=1)
    t0 = datetime.combine(d, datetime.min.time(), tzinfo=tz) + timedelta(hours=9)
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        db.query(ActivityEvent).delete()
        _worked(db, t0, 5, 55, every=10)
    with session() as db:
        v = timetrack.day(db, "Acme Robotics", d)
        assert [(r["tracker_id"], r["minutes"]) for r in v["rows"]] == [("ACME-42", 45)]
    page = board.get(f"/time/{d.isoformat()}?client=Acme Robotics").text
    assert 'data-start="09:05" data-end="09:55"' in page, "Correct fills the times worked"
    form = {"client": "Acme Robotics", "project": "billing-api", "tracker_id": "ACME-57"}
    r = board.post(
        f"/time/{d.isoformat()}/entries", data={**form, "start": "09:05", "end": "09:55"}
    )
    assert "raised the day" not in r.text
    with session() as db:
        v = timetrack.day(db, "Acme Robotics", d)
        assert [(r["tracker_id"], r["minutes"]) for r in v["rows"]] == [("ACME-57", 45)]


def test_a_correction_says_when_rounding_raised_the_total(s, board):
    tz = ZoneInfo(s.timezone)
    d = datetime.now(tz).date() - timedelta(days=1)
    t0 = datetime.combine(d, datetime.min.time(), tzinfo=tz) + timedelta(hours=9)
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        db.query(ActivityEvent).delete()
        _worked(db, t0, 5, 55, every=10)
    form = {"client": "Acme Robotics", "project": "billing-api", "tracker_id": "ACME-57"}
    r = board.post(
        f"/time/{d.isoformat()}/entries", data={**form, "start": "09:00", "end": "09:45"}
    )
    text = html.unescape(r.text)
    assert "raised the day's total by 0h 15m through rounding, though it added 0h 05m" in text
    assert "raised the day's total 0h 15m through rounding" in text, "and on the row"
    with session() as db:
        v = timetrack.day(db, "Acme Robotics", d)
        assert v["minutes"] == 60 and v["exact_minutes"] == 55


def test_unattended_replies_wait_to_be_kept_when_the_setting_is_on(s, board, monkeypatch):
    """#79: a prompt at 14:00 starts a long task; replies keep finishing until 15:10 with no
    prompt in between. Off (the default), all 70 minutes count, as before. With
    unattended_minutes = 30, 14:30-15:10 is left out and listed to keep or drop."""
    tz = ZoneInfo(s.timezone)
    d = (datetime.now(tz) - timedelta(days=2)).date()
    t0 = datetime.combine(d, datetime.min.time(), tzinfo=tz) + timedelta(hours=14)
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        db.query(ActivityEvent).delete()
        for kind, m in [("prompt", 0), *(("stop", m) for m in range(7, 71, 7))]:
            timetrack.record(
                db,
                dir="billing-api",
                branch="acme-42-retries",
                session_id="s1",
                event=kind,
                at=t0 + timedelta(minutes=m),
            )
    with session() as db:
        v = timetrack.day(db, "Acme Robotics", d)
        assert v["exact_minutes"] == 70 and v["possible"] == []
    monkeypatch.setattr(s, "unattended_minutes", 30)
    with session() as db:
        v = timetrack.day(db, "Acme Robotics", d)
        assert v["exact_minutes"] == 30
        (p,) = v["possible"]
        assert p["unattended"] and p["tracker_id"] == "ACME-42" and p["replies"] == 6
        assert (p["start"], p["end"]) == (t0 + timedelta(minutes=30), t0 + timedelta(minutes=70))
        assert timetrack.to_settle(v)["possible"] == 1
        (seen,) = timetrack.for_session(v, {})["possible"]
        assert seen["unattended"] and seen["minutes"] == 40
    page = html.unescape(board.get(f"/time/{d.isoformat()}?client=Acme Robotics").text)
    assert "6 replies with no prompt since" in page
    with session() as db:
        assert timetrack.settle_possible(db, "Acme Robotics", d, p["id"], keep=True) == "kept"
    with session() as db:
        v = timetrack.day(db, "Acme Robotics", d)
        assert v["exact_minutes"] == 70 and v["possible"] == []
        (kept,) = [r for r in v["rows"] if r["kind"] == "entry"]
        assert kept["tracker_id"] == "ACME-42"
        timetrack.remove(db, kept["id"], source="test")
    with session() as db:
        assert timetrack.settle_possible(db, "Acme Robotics", d, p["id"], keep=False) == "dropped"
    with session() as db:
        v = timetrack.day(db, "Acme Robotics", d)
        assert v["exact_minutes"] == 30 and v["possible"] == []


def _asked(db, at, branch="acme-42-retries", tickets=None, sid="s1", kind="prompt"):
    return timetrack.record(
        db,
        dir="billing-api",
        branch=branch,
        session_id=sid,
        event=kind,
        at=at,
        tickets=tickets,
    )


def test_a_prompt_keeps_only_tickets_from_the_clients_own_families(s):
    """#78: ids the hook found in a prompt count only if the client already has tickets with
    that prefix; a named ticket holds for the session's next prompts until another is named or
    the branch's ticket changes."""
    t0 = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        db.query(ActivityEvent).delete()
        m = iter(range(0, 600, 5))

        def at():
            return t0 + timedelta(minutes=next(m))

        assert _asked(db, at(), tickets=["UTF-8", "GLOBEX-3", "ACME-57"]).prompt_ticket == "ACME-57"
        assert _asked(db, at(), kind="stop").prompt_ticket is None  # replies go with their prompt
        db.flush()
        assert _asked(db, at()).prompt_ticket == "ACME-57"  # "ok, keep going"
        db.flush()
        assert _asked(db, at(), tickets=["acme-0061"]).prompt_ticket == "ACME-61"
        db.flush()
        assert _asked(db, at(), branch="acme-70-exports").prompt_ticket is None  # new branch
        assert _asked(db, at(), sid="s2").prompt_ticket is None  # another session
        assert _asked(db, at(), tickets=["not a ticket", 7, None]).prompt_ticket is None
        # A client that doesn't work in tickets: nothing in a prompt is one either.
        service.set_branch_tickets(db, "Acme Robotics", False, source="test")
        assert _asked(db, at(), sid="s3", tickets=["ACME-57"]).prompt_ticket is None


def test_rows_say_what_prompts_named_and_can_take_that_ticket(s, board, token, monkeypatch):
    """#78: a morning on ACME-42's branch whose prompts named ACME-57. By default the row stays on
    ACME-42 and says so; with ticket_from_prompts on, the time goes to ACME-57."""
    tz = ZoneInfo(s.timezone)
    d = (datetime.now(tz) - timedelta(days=1)).date()
    t0 = datetime.combine(d, datetime.min.time(), tzinfo=tz) + timedelta(hours=9)
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        db.query(ActivityEvent).delete()
    auth = {"authorization": f"Bearer {token}"}
    body = {"dir": "billing-api", "branch": "acme-42-retries", "session_id": "s1"}
    assert board.post(
        "/api/activity", json={**body, "event": "prompt", "tickets": ["ACME-42"]}, headers=auth
    ).json()["recorded"]
    events = [
        {**body, "event": kind, "at": (t0 + timedelta(minutes=m)).isoformat(), **extra}
        for kind, m, extra in [
            ("prompt", 0, {}),
            ("stop", 10, {}),
            ("prompt", 12, {"tickets": ["ACME-57"]}),
            ("stop", 30, {}),
            ("prompt", 32, {}),
            ("stop", 60, {}),
        ]
    ]
    assert board.post("/api/activity/batch", json={"events": events}, headers=auth).json() == {
        "added": 6,
        "skipped": 0,
    }
    with session() as db:
        live = db.scalars(select(ActivityEvent).where(ActivityEvent.source == "live")).one()
        assert live.prompt_ticket == "ACME-42"
        v = timetrack.day(db, "Acme Robotics", d)
        (row,) = v["rows"]
        assert row["tracker_id"] == "ACME-42" and row["ticket_from"] == "branch"
        assert row["prompts_named"] == ["ACME-57"]
        (seen,) = timetrack.for_session(v, {})["rows"]
        assert seen["prompts_named"] == ["ACME-57"]
    page = html.unescape(board.get(f"/time/{d.isoformat()}?client=Acme Robotics").text)
    assert "prompts named ACME-57" in page
    monkeypatch.setattr(s, "ticket_from_prompts", True)
    with session() as db:
        v = timetrack.day(db, "Acme Robotics", d)
        got = {r["tracker_id"]: (r["minutes"], r["ticket_from"]) for r in v["rows"]}
        assert got == {"ACME-42": (15, "branch"), "ACME-57": (45, "prompt")}
    assert "from prompts" in board.get(f"/time/{d.isoformat()}?client=Acme Robotics").text


def test_days_not_entered_wait_under_needs_you_until_they_are(s, board, monkeypatch):
    """#87: with `unentered_days` set, a day with time that isn't in the client's tracker stays
    under Needs you (and in the count beside Today) after its week has gone by; today isn't
    listed, since it isn't over, and a day leaves the list as soon as it's entered."""
    from test_web import _rpc

    monkeypatch.setattr(s, "time_tracker", "Toggl")
    tz = ZoneInfo(s.timezone)
    today = datetime.now(tz).date()
    old, recent = today - timedelta(days=10), today - timedelta(days=2)
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        for d in (old, recent, today):
            at = datetime.combine(d, datetime.min.time(), tzinfo=tz) + timedelta(hours=9)
            _worked(db, at, 0, 60, branch="feature/acme-42-retries")
    with session() as db:
        assert timetrack.unentered(db, "Acme Robotics") == [], "off by default"
    assert "Not entered" not in board.get("/?client=Acme Robotics").text

    monkeypatch.setattr(s, "unentered_days", 14)
    with session() as db:
        got = timetrack.unentered(db, "Acme Robotics")
        assert [(u["client"], u["day"], u["minutes"]) for u in got] == [
            ("Acme Robotics", old, 60),
            ("Acme Robotics", recent, 60),
        ]
        assert timetrack.unentered(db, timetrack.ALL) == got
    with session() as db:
        _, tok = tokens.new(db, "session")
    call = {"name": "time_week", "arguments": {"client": "Acme Robotics"}}
    r = _rpc(board, tok, "tools/call", call)
    week = json.loads(r.json()["result"]["content"][0]["text"])
    assert week["not_entered"] == [
        {
            "client": "Acme Robotics",
            "date": old.isoformat(),
            "minutes": 60,
            "changed_since_entered": False,
        },
        {
            "client": "Acme Robotics",
            "date": recent.isoformat(),
            "minutes": 60,
            "changed_since_entered": False,
        },
    ], "sessions get the same list, earlier weeks' days too"
    page = board.get("/?client=Acme Robotics").text
    assert f"/time/{old}?client=Acme%20Robotics" in page and "Not entered" in page
    assert "2 days not entered in your time tracker" in page, "counted beside Today"

    with session() as db:
        timetrack.mark_entered(db, "Acme Robotics", old, source="mcp", settled=True)
    with session() as db:
        assert [u["day"] for u in timetrack.unentered(db, "Acme Robotics")] == [recent]
    monkeypatch.setattr(s, "time_tracker", "")
    with session() as db:
        assert timetrack.unentered(db, "Acme Robotics") == [], "only clients with a tracker"


def test_a_day_changed_after_it_was_entered_waits_under_needs_you(s, board, monkeypatch):
    """#106: with `unentered_days` set, an entered day whose work changes later (a late import)
    is listed under Needs you and in `time_week`'s `not_entered` as changed since entered, even
    after its week has gone by, until it's kept as entered; a day copied from the tracker never
    is."""
    from test_web import _rpc

    monkeypatch.setattr(s, "time_tracker", "Toggl")
    monkeypatch.setattr(s, "unentered_days", 14)
    tz = ZoneInfo(s.timezone)
    today = datetime.now(tz).date()
    old, copied = today - timedelta(days=10), today - timedelta(days=9)
    nine = timedelta(hours=9)
    t0, t1 = (datetime.combine(d, datetime.min.time(), tzinfo=tz) + nine for d in (old, copied))
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        _worked(db, t0, 0, 60, branch="feature/acme-42-retries")
        _worked(db, t1, 0, 60, branch="feature/acme-42-retries")
    with session() as db:
        timetrack.mark_entered(db, "Acme Robotics", old, source="mcp", settled=True)
        entries = [{"start": t1.isoformat(), "end": (t1 + timedelta(hours=1)).isoformat()}]
        timetrack.mark_entered(db, "Acme Robotics", copied, source="mcp", entries=entries)
    with session() as db:
        assert timetrack.unentered(db, "Acme Robotics") == []

    with session() as db:  # a late import adds work to both days
        _worked(db, t0, 120, 170, branch="feature/acme-42-retries")
        _worked(db, t1, 120, 170, branch="feature/acme-42-retries")
    with session() as db:
        got = timetrack.unentered(db, "Acme Robotics")
        assert [(u["day"], u["changed"]) for u in got] == [(old, True)], "not the copied day"
        assert got[0]["minutes"] > 60
        _, tok = tokens.new(db, "session")
    call = {"name": "time_week", "arguments": {"client": "Acme Robotics"}}
    r = _rpc(board, tok, "tools/call", call)
    week = json.loads(r.json()["result"]["content"][0]["text"])
    assert [(u["date"], u["changed_since_entered"]) for u in week["not_entered"]] == [
        (old.isoformat(), True)
    ]
    page = board.get("/?client=Acme Robotics").text
    assert "Changed since entered" in page and f"/time/{old}?client=Acme%20Robotics" in page
    assert "1 day changed since it was entered in your time tracker" in page
    assert "not entered in your time tracker" not in page

    r = board.post(f"/time/{old}/keep", data={"client": "Acme Robotics"}, follow_redirects=False)
    assert r.status_code == 303 and "Kept" in r.headers["location"]
    with session() as db:
        assert timetrack.unentered(db, "Acme Robotics") == [], "kept as entered: off the list"


def test_projects_without_a_client_can_be_entered_and_a_client_can_opt_out(s, board, monkeypatch):
    """#103: with the instance's tracker set, a day of projects without a client is marked
    entered on its page and over MCP (client "" or "No client"), and leaves Needs you; a client
    whose tracker name is saved empty isn't entered anywhere, not sent to the instance's."""
    from ledger import tracker
    from test_web import _rpc

    monkeypatch.setattr(s, "time_tracker", "Toggl")
    monkeypatch.setattr(s, "unentered_days", 14)
    tz = ZoneInfo(s.timezone)
    today = datetime.now(tz).date()
    days = [today - timedelta(days=n) for n in (3, 2)]
    with session() as db:
        service.add_project(db, "billing-api", dirs=["billing-api"])
        for d in days:
            at = datetime.combine(d, datetime.min.time(), tzinfo=tz) + timedelta(hours=9)
            _worked(db, at, 0, 60, branch="feature/abc-1")
    with session() as db:
        assert [u["day"] for u in timetrack.unentered(db, timetrack.ALL)] == days
        _, tok = tokens.new(db, "session")
    page = board.get(f"/time/{days[0]}?client=No+client").text
    assert "Enter in Toggl" in page
    r = board.post(
        f"/time/{days[0]}/entered",
        data={"client": "No client", "as_is": "1"},
        follow_redirects=False,
    )
    assert r.status_code == 303 and "Marked+as+entered" in r.headers["location"]
    args = {"client": "", "date": days[1].isoformat(), "settled": True}
    call = {"name": "mark_entered", "arguments": args}
    out = json.loads(_rpc(board, tok, "tools/call", call).json()["result"]["content"][0]["text"])
    assert "error" not in out, out
    assert "In Toggl" in board.get(f"/time/{days[1]}?client=No+client").text
    with session() as db:
        assert timetrack.unentered(db, timetrack.ALL) == []

        service.add_project(db, "web-app", client="Acme Robotics")
        assert tracker.get(db, "Acme Robotics")["name"] == "Toggl", "never set: the instance's"
        tracker.save(db, "Acme Robotics", name="")
        db.commit()
        assert tracker.get(db, "Acme Robotics")["name"] == "", "saved empty: none"
        tracker.save(db, "Acme Robotics", where="nowhere")
        assert tracker.get(db, "Acme Robotics")["name"] == "", "other fields leave it"


def test_a_change_of_rounding_rules_isnt_a_change_of_work(s, board, monkeypatch):
    """#91: an entered day remembers the work it was made from. Rows rounded differently by a
    later release (here: the saved rows and entries made to look like an older rule's) leave it
    as entered; a day entered before it knew its work can be kept as entered; real work still
    shows as changed."""
    monkeypatch.setattr(s, "time_tracker", "Toggl")
    tz = ZoneInfo(s.timezone)
    d = datetime.now(tz).date() - timedelta(days=1)
    t0 = datetime.combine(d, datetime.min.time(), tzinfo=tz) + timedelta(hours=9)
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        _worked(db, t0, 0, 50, branch="feature/acme-42-retries")
    with session() as db:
        timetrack.mark_entered(db, "Acme Robotics", d, source="mcp", settled=True)

    def older_rule(keep_work: bool):
        """What an older release would have entered: the same work, rows split differently."""
        with session() as db:
            t = db.scalars(select(EnteredDay)).one()
            went = json.loads(t.entries)
            went[0]["end"] = (t0 + timedelta(minutes=60)).isoformat()
            t.entries, t.rows_hash = json.dumps(went), "an older rounding"
            if not keep_work:
                t.work_hash = None

    older_rule(keep_work=True)
    with session() as db:
        assert timetrack.day(db, "Acme Robotics", d)["entered"]["changed"] is False

    older_rule(keep_work=False)  # entered before 0.4.12
    with session() as db:
        e = timetrack.day(db, "Acme Robotics", d)["entered"]
        assert e["changed"] is True and [x["start"] for x in e["differs"]] == [t0]
    page = board.get(f"/time/{d}?client=Acme Robotics").text
    assert "Not as it was entered: 9:00am–" in page and "Keep as entered" in page
    r = board.post(f"/time/{d}/keep", data={"client": "Acme Robotics"}, follow_redirects=False)
    assert r.status_code == 303 and "Kept" in r.headers["location"]
    with session() as db:
        assert timetrack.day(db, "Acme Robotics", d)["entered"]["changed"] is False
        assert db.scalars(select(EnteredDay)).one().entries.count("T10:00") == 1, "tracker as is"

    with session() as db:  # more work on that day is a change
        _worked(db, t0, 120, 170, branch="feature/acme-42-retries")
    with session() as db:
        assert timetrack.day(db, "Acme Robotics", d)["entered"]["changed"] is True


def test_a_block_that_crosses_midnight_counts_on_both_days(s):
    """#100: a reply finishing after midnight, or replies running past it, count up to midnight
    on the first day and from it on the second, not on neither."""
    tz = ZoneInfo(s.timezone)
    day1 = datetime.now(tz).date() - timedelta(days=5)
    day2 = day1 + timedelta(days=1)
    night = datetime.combine(day2, datetime.min.time(), tzinfo=tz)  # the midnight between them

    def events(session_id, folder, marks):
        for minutes, kind in marks:
            timetrack.record(
                db,
                dir=folder,
                branch="feature/acme-42-x",
                session_id=session_id,
                event=kind,
                at=night + timedelta(minutes=minutes),
                source="import",
                capped=False,
            )

    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        service.add_project(db, "mobile-app", client="Globex", dirs=["mobile-app"])
        # One long reply: asked at 22:45, finished at 0:14 (within max_reply_minutes).
        events("s1", "billing-api", [(-75, "prompt"), (14, "stop")])
        # Replies every 15 minutes from 22:40 until 0:40.
        events("s2", "mobile-app", [(-80, "prompt")] + [(m, "stop") for m in range(-65, 41, 15)])
    with session() as db:
        assert timetrack.day_own(db, "Acme Robotics", day1)["exact_minutes"] == 75
        assert timetrack.day_own(db, "Acme Robotics", day2)["exact_minutes"] == 14
        assert timetrack.day_own(db, "Globex", day1)["exact_minutes"] == 80
        assert timetrack.day_own(db, "Globex", day2)["exact_minutes"] == 40
        # The other day's events aren't the day's own: nothing else about it changes.
        assert timetrack.day_own(db, "Acme Robotics", day2)["imported"] == 1
