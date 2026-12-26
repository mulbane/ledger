"""Projects, handoffs, decisions, questions and standups, against the test database."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from ledger import service, work
from ledger.db import session
from ledger.models import StandupNote


def _tz(s):
    return ZoneInfo(s.timezone)


def test_a_project_is_added_by_name_with_its_client_and_folders():
    with session() as db:
        p = service.add_project(
            db, "billing-api", client="Acme Robotics", dirs=["billing-api"], priority=1
        )
        assert p.client == "Acme Robotics" and p.dirs == ["billing-api"]
        with pytest.raises(service.WriteRefused, match="Only the owner"):
            service.add_project(db, "mobile-app", source="mcp")
        with pytest.raises(service.WriteRefused, match="AWS access key"):
            service.add_project(db, "other", client="AKIAABCDEFGHIJKLMNOP")
        with pytest.raises(service.WriteRefused, match="not owner/repo"):
            service.add_project(db, "acme/billing")
        with pytest.raises(service.WriteRefused, match="already a project"):
            service.add_project(db, "Billing-API")
    with session() as db:
        assert service.find(db, "BILLING-api").client == "Acme Robotics"


def test_a_handoff_is_a_ticket_and_a_state_and_nothing_else():
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics")
    with session() as db:
        work.record(db, "billing-api", tracker_id="abc-1", state="In Progress", source="mcp")
        work.record(
            db,
            "billing-api",
            tracker_id="ABC-2",
            state="blocked",
            source="mcp",
            next_step="Waiting on the reviewer",
        )
        work.record(db, "billing-api", tracker_id="ABC-3", state="started", source="mcp")
        work.record(db, "billing-api", tracker_id="ABC-3", state="done", source="mcp")
    with session() as db:
        b = work.brief(db, "billing-api")
        assert [i["tracker_id"] for i in b["open_items"]] == ["ABC-2", "ABC-1"]
        assert b["client"] == "Acme Robotics" and b["next_step"] == "Waiting on the reviewer"
        for prose in ({"done": "x"}, {"remaining": "z"}, {"decisions": "y"}, {"follow_up": "w"}):
            with pytest.raises(service.WriteRefused, match="references only"):
                work.record(
                    db, "billing-api", tracker_id="ABC-4", state="started", source="mcp", **prose
                )
        with pytest.raises(service.WriteRefused, match="Unknown field"):
            work.record(db, "billing-api", tracker_id="ABC-4", state="started", source="x", eta=1)
        with pytest.raises(service.WriteRefused, match="ticket like ABC-123"):
            work.record(db, "billing-api", tracker_id="fix the thing", state="started", source="x")
        with pytest.raises(service.WriteRefused, match="state must be"):
            work.record(db, "billing-api", tracker_id="ABC-4", state="paused", source="x")
        with pytest.raises(service.WriteRefused, match="limit is 140"):
            work.record(
                db,
                "billing-api",
                tracker_id="ABC-4",
                state="started",
                source="x",
                next_step="x" * 141,
            )
        with pytest.raises(service.WriteRefused, match="a token"):
            service.update_project(db, "billing-api", source="mcp", next_step="use ghp_" + "a" * 36)
        with pytest.raises(service.WriteRefused, match="owner's to change"):
            service.update_project(db, "billing-api", source="mcp", priority=1)
        nxt = work.whats_next(db)
        assert nxt[0]["project"] == "billing-api" and nxt[0]["first"]["state"] == "blocked"


def test_handoff_notes_only_when_the_instance_allows_them(s, monkeypatch):
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics")
    monkeypatch.setattr(s, "references_only", False)
    with session() as db:
        h = work.record(
            db, "billing-api", tracker_id="ABC-1", state="started", source="x", done="Wrote tests"
        )
        assert h.done == "Wrote tests"
        with pytest.raises(service.WriteRefused, match="references only"):
            work.record(
                db, "billing-api", tracker_id="ABC-1", state="started", source="x", ref="abc"
            )
    monkeypatch.setattr(s, "references_only", True)
    monkeypatch.setattr(s, "free_text_allowed", ["handoff_notes"])
    with session() as db:
        work.record(db, "billing-api", tracker_id="ABC-1", state="done", source="x", remaining="r")
        with pytest.raises(service.WriteRefused, match="questions can't be recorded"):
            work.record_question(db, "billing-api", text="Who signs off?", source="x")
        with pytest.raises(service.WriteRefused, match="decisions can't be recorded"):
            work.record_decision(db, "billing-api", tracker_id="ABC-1", text="x", source="x")


def test_settings_change_ids_states_limits_and_sensitive_patterns(s, monkeypatch):
    monkeypatch.setattr(s, "tracker_id_pattern", r"^#\d+$")
    monkeypatch.setattr(s, "task_states", ["open", "closed"])
    monkeypatch.setattr(s, "next_step_max", 10)
    monkeypatch.setattr(s, "sensitive_patterns", {"an internal host": r"\.corp\.example\b"})
    with session() as db:
        service.add_project(db, "billing-api")
        work.record(db, "billing-api", tracker_id="#12", state="open", source="x")
        with pytest.raises(service.WriteRefused, match="state must be one of: open, closed"):
            work.record(db, "billing-api", tracker_id="#12", state="done", source="x")
        with pytest.raises(service.WriteRefused, match="limit is 10"):
            work.record(
                db, "billing-api", tracker_id="#12", state="open", source="x", next_step="x" * 11
            )
        with pytest.raises(service.WriteRefused, match="an internal host"):
            work.record_question(db, "billing-api", text="Is ci.corp.example up?", source="x")


def test_the_write_cap_holds(s, monkeypatch):
    monkeypatch.setattr(s, "writes_per_hour", 2)
    with session() as db:
        service.add_project(db, "billing-api")
    with session() as db:
        work.record(db, "billing-api", tracker_id="ABC-1", state="started", source="x")
    with session() as db:
        work.record(db, "billing-api", tracker_id="ABC-2", state="started", source="x")
    with session() as db, pytest.raises(service.WriteRefused, match="Write cap"):
        work.record(db, "billing-api", tracker_id="ABC-1", state="done", source="x")
    # The user's own writes are never refused, and don't use up the sessions' share.
    for who in ("board:sam", "cli"):
        with session() as db:
            work.record(db, "billing-api", tracker_id="ABC-1", state="done", source=who)
    monkeypatch.setattr(s, "writes_per_hour", 3)
    with session() as db:
        work.record(db, "billing-api", tracker_id="ABC-3", state="started", source="x")


def _at(project, tid, state, when):
    with session() as db:
        h = work.record(db, project, tracker_id=tid, state=state, source="mcp")
        db.flush()
        h.created_at = when


def test_a_standup_covers_the_last_working_day_for_one_client():
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics")
        service.add_project(db, "mobile-app", client="Acme Robotics")
        service.add_project(db, "data-pipeline", client="Globex")

    def at_(day, hour, project, tid, state):
        _at(project, tid, state, datetime.fromisoformat(f"{day}T{hour:02d}:00:00-05:00"))

    at_("2026-03-05", 10, "billing-api", "ABC-1", "started")  # Thursday
    at_("2026-03-06", 9, "billing-api", "ABC-1", "in progress")  # Friday
    at_("2026-03-06", 15, "billing-api", "ABC-1", "in review")
    at_("2026-03-06", 11, "mobile-app", "ABC-2", "blocked")
    at_("2026-03-06", 12, "data-pipeline", "GLX-9", "done")  # another client
    at_("2026-03-09", 9, "billing-api", "ABC-3", "started")  # Monday itself: not yesterday
    with session() as db:
        st = work.standup(db, "acme robotics", today=date(2026, 3, 9))
    assert st["day"] == "2026-03-06", "Monday's standup covers Friday"
    moved = {m["tracker_id"]: m for m in st["moved"]}
    assert set(moved) == {"ABC-1", "ABC-2"}
    assert moved["ABC-1"]["from"] == "started" and moved["ABC-1"]["to"] == "in review"
    assert moved["ABC-1"]["states"] == ["in progress", "in review"]
    assert [b["tracker_id"] for b in st["blocked"]] == ["ABC-2"]
    assert {n["tracker_id"] for n in st["now"]} == {"ABC-1", "ABC-3"}
    with session() as db, pytest.raises(LookupError):
        work.standup(db, "Nobody")


def test_standup_notes_are_saved_replaced_and_read_back_the_next_day(board):
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics")
        work.record(db, "billing-api", tracker_id="ABC-1", state="in progress", source="mcp")
    with session() as db:
        for today in ("Finish ABC-1", "Finish ABC-1 review"):
            work.save_standup(
                db,
                "acme robotics",
                "2026-03-08",
                yesterday="y1",
                today=today,
                blockers="",
                source="mcp",
            )
    with session() as db:
        notes = work.standups(db)["Acme Robotics"]
        assert len(notes) == 1 and notes[0].today == "Finish ABC-1 review", "a re-save replaces"
        st = work.standup(db, "acme robotics", today=date(2026, 3, 9))
        assert st["previous_notes"]["today"] == "Finish ABC-1 review"
        assert work.standup(db, "acme robotics", today=date(2026, 3, 8))["previous_notes"] is None

        def save(day, **kw):
            parts = {"yesterday": "y", "today": "t", "blockers": "", **kw}
            return work.save_standup(db, "acme robotics", day, source="mcp", **parts)

        with pytest.raises(service.WriteRefused, match="ARN"):
            save("2026-03-09", yesterday="arn:aws:s3:::x")
        with pytest.raises(service.WriteRefused, match="limit is 2000"):
            save("2026-03-09", yesterday="x" * 2001)
        with pytest.raises(service.WriteRefused, match="YYYY-MM-DD"):
            save("March 9")
        with pytest.raises(LookupError):
            work.save_standup(
                db, "nobody", "2026-03-09", yesterday="y", today="t", blockers="", source="mcp"
            )
        assert save("2026-03-09", yesterday="Deployed to staging-2").yesterday == (
            "Deployed to staging-2"
        ), "hostnames pass"
        assert save("2026-03-10", yesterday="  ", today="Real").today == "Real"
        with pytest.raises(service.WriteRefused, match="empty"):
            save("2026-03-11", yesterday=" ", today="")
    page = board.get("/standups").text
    assert "Acme Robotics" in page and "Finish ABC-1 review" in page and "Copy" in page


def test_a_decision_stays_in_every_brief_and_standup_until_it_is_posted(board):
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics")
        work.record(db, "billing-api", tracker_id="ABC-1", state="in review", source="mcp")
    with session() as db:
        first = work.record_decision(
            db,
            "billing-api",
            tracker_id="abc-1",
            text="Split  goes with the later rebuild",
            source="mcp",
        )
        second = work.record_decision(
            db, "billing-api", tracker_id="ABC-2", text="Keep the old client", source="mcp"
        )
        db.flush()
        first_id, second_id = first.id, second.id
        assert first.tracker_id == "ABC-1" and first.text == "Split goes with the later rebuild"
        for bad, match in (
            ({"tracker_id": "nope", "text": "x"}, "ticket like"),
            ({"tracker_id": "ABC-1", "text": "x" * 141}, "limit is 140"),
            ({"tracker_id": "ABC-1", "text": "  "}, "empty"),
            ({"tracker_id": "ABC-1", "text": "account 123456789012"}, "12-digit"),
        ):
            with pytest.raises(service.WriteRefused, match=match):
                work.record_decision(db, "billing-api", source="mcp", **bad)
    with session() as db:
        brief = work.brief(db, "billing-api")
        assert [d["id"] for d in brief["unposted_decisions"]] == [first_id, second_id]
        work.mark_posted(db, first_id, source="mcp")
    with session() as db:
        assert [d["id"] for d in work.brief(db, "billing-api")["unposted_decisions"]] == [second_id]
        st = work.standup(db, "acme robotics", today=date.today() + timedelta(days=1))
        assert [d["decision"] for d in st["unposted_decisions"]] == ["Keep the old client"]
        with pytest.raises(service.WriteRefused, match="already marked posted"):
            work.mark_posted(db, first_id, source="mcp")
        with pytest.raises(service.WriteRefused, match="No decision"):
            work.mark_posted(db, 9999, source="mcp")
    assert "Keep the old client" in board.get("/").text
    page = board.get("/projects/billing-api").text
    assert "Keep the old client" in page and "Split goes with" not in page


def test_earlier_work_can_be_backfilled_with_when_it_happened(s):
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", next_step="Today's step")
    three_days = (datetime.now(UTC) - timedelta(days=3)).date().isoformat()
    with session() as db:
        h = work.record(
            db,
            "billing-api",
            tracker_id="ABC-5",
            state="done",
            source="mcp",
            at=three_days,
            next_step="Old step",
        )
        db.flush()
        assert h.source == "mcp:backfill" and h.created_at.date().isoformat() == three_days
        for bad, match in (
            ((datetime.now(UTC) + timedelta(days=1)).isoformat(), "future"),
            ((datetime.now(UTC) - timedelta(days=61)).date().isoformat(), "60 days"),
            ("last tuesday", "YYYY-MM-DD"),
        ):
            with pytest.raises(service.WriteRefused, match=match):
                work.record(
                    db, "billing-api", tracker_id="ABC-6", state="done", source="mcp", at=bad
                )
    today = datetime.now(_tz(s)).date().isoformat()
    with session() as db:  # today's date is never "in the future", even before noon
        work.record(db, "billing-api", tracker_id="ABC-7", state="started", source="x", at=today)
    with session() as db:
        p = service.find(db, "billing-api")
        assert p.next_step == "Today's step", "a backfill doesn't overwrite today's next step"
        assert [w["tracker_id"] for w in work.wins(db, [p.id])] == ["ABC-5"]
        for st in ("in review", "done"):
            work.record(db, "billing-api", tracker_id="ABC-8", state=st, source="x", at=three_days)
        w = work.wins(db, [p.id])
        assert [(x["tracker_id"], x["state"]) for x in w].count(("ABC-8", "done")) == 1
        assert len(w) == 2, "one row per ticket, at its furthest"


def test_questions_titles_todo_and_dropped_decisions(board, stranger):
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        work.record(
            db,
            "billing-api",
            tracker_id="ABC-1",
            state="in progress",
            source="mcp",
            title="Migrate billing to the new API",
        )
        work.record(db, "billing-api", tracker_id="ABC-9", state="todo", source="mcp")
        q = work.record_question(
            db,
            "billing-api",
            text="Should the migration keep the old invoice numbers?",
            tracker_id="abc-1",
            ask="finance lead",
            source="mcp",
        )
        d1 = work.record_decision(
            db, "billing-api", tracker_id="ABC-1", text="Split later", source="mcp"
        )
        db.flush()
        qid, did = q.id, d1.id
        with pytest.raises(service.WriteRefused, match="limit is 300"):
            work.record_question(db, "billing-api", text="x" * 301, source="mcp")
        with pytest.raises(service.WriteRefused, match="limit is 80"):
            work.record(
                db, "billing-api", tracker_id="ABC-2", state="todo", source="x", title="t" * 81
            )
    with session() as db:
        pid = service.find(db, "billing-api").id
        brief = work.brief(db, "billing-api")
        assert [x["id"] for x in brief["open_questions"]] == [qid]
        rows = {t["tracker_id"]: t for t in work.tickets(db, [pid])}
        assert rows["ABC-1"]["title"] == "Migrate billing to the new API"
        assert rows["ABC-9"]["state"] == "todo"
        st = work.standup(db, "acme robotics", today=date.today() + timedelta(days=1))
        assert {m["tracker_id"] for m in st["moved"]} == {"ABC-1"}, "todo isn't a move"
        with pytest.raises(service.WriteRefused, match="why"):
            work.drop_decision(db, did, reason=" ", source="mcp")
        work.drop_decision(db, did, reason="duplicate of an earlier one", source="mcp")
    home = board.get("/?client=Acme Robotics").text
    assert "1 question to take in" in home and "old invoice numbers" in home
    assert "Migrate billing to the new API" in home
    assert stranger.post(f"/questions/{qid}/done", data={"answer": "no"}).status_code == 403
    board.post(f"/questions/{qid}/done", data={"answer": "Keep them", "back": "/"})
    with session() as db:
        assert work.open_questions(db, [pid]) == []
        assert work.unposted(db, [pid]) == []


def test_two_pages_at_once_past_the_cutoff_both_show_the_saved_notes(s):
    """Two requests past the cutoff both find no notes and both save the draft. The second
    must still show the notes, not fail: on SQLite its write fails as "database is locked"
    (its snapshot is older than the first's write), elsewhere as a duplicate whose re-read may
    not see the first's row (MariaDB reads from the transaction's snapshot)."""
    tz = _tz(s)
    today = datetime.now(tz).date()
    friday = today - timedelta(days=(today.weekday() - 4) % 7 or 7)
    monday = friday + timedelta(days=3)
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics")
    with session() as db:
        work.record(
            db,
            "billing-api",
            tracker_id="ABC-1",
            state="done",
            source="x",
            title="Webhook retries",
            at=friday.isoformat(),
        )
    after = datetime.combine(monday, datetime.min.time(), tzinfo=tz).replace(hour=10, minute=31)
    with session() as first:
        assert first.query(StandupNote).count() == 0  # this request's view of the database
        with session() as second:
            assert work.todays_notes(second, "acme robotics", now=after)["state"] == "frozen"
        t = work.todays_notes(first, "acme robotics", now=after)
        assert t["state"] in ("saved", "frozen")
        assert t["notes"].yesterday.startswith("**Webhook retries")
    with session() as db:
        assert db.query(StandupNote).count() == 1


def test_the_draft_standup_is_saved_at_the_cutoff_on_standup_days(s):
    tz = _tz(s)
    today = datetime.now(tz).date()
    friday = today - timedelta(days=(today.weekday() - 4) % 7 or 7)
    monday = friday + timedelta(days=3)
    saturday_after = monday + timedelta(days=5)
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", next_step="Open the PR")
    with session() as db:  # Friday: one ticket done, one moving, one blocked
        for tid, state, title in (
            ("ABC-1", "done", "Webhook retries"),
            ("ABC-2", "in progress", None),
            ("ABC-3", "blocked", "Invoice rounding"),
        ):
            work.record(
                db,
                "billing-api",
                tracker_id=tid,
                state=state,
                source="x",
                title=title or "",
                at=friday.isoformat(),
            )
        work.record_decision(db, "billing-api", tracker_id="ABC-2", text="Split", source="x")

    def at(d, h, m):
        return datetime.combine(d, datetime.min.time(), tzinfo=tz).replace(hour=h, minute=m)

    with session() as db:
        t = work.todays_notes(db, "acme robotics", now=at(monday, 9, 0))
        d = t["draft"]
        assert t["state"] == "draft" and d["covers"] == friday.isoformat(), "Monday covers Friday"
        # A summary of the day, not a line per ticket; each ticket is in the notes for questions.
        assert d["wins"] == ""
        assert d["yesterday"].startswith("**Webhook retries: done.**"), d["yesterday"]
        assert "Invoice rounding" not in d["yesterday"], "a blocked ticket is under Blockers"
        assert d["today"] == "**ABC-2: keep going.**"
        assert d["blockers"].startswith("**Blocked: Invoice rounding (ABC-3).** Blocked since Fri ")
        assert "ABC-1 Webhook retries: done." in d["details"]
        assert "ABC-3 Invoice rounding: blocked." in d["details"]
        spoken = (d["yesterday"], d["today"], d["blockers"])
        assert sum(len(x.split()) for x in spoken) <= 60, "short enough to say"
    with session() as db:  # past the cutoff on a standup day: saved as the day's notes, once
        t = work.todays_notes(db, "acme robotics", now=at(monday, 10, 31))
        assert t["state"] == "frozen" and t["notes"].yesterday.startswith("**Webhook retries")
        assert "ABC-1 Webhook retries" in t["notes"].details, "the notes for questions are kept"
    with session() as db:
        assert work.todays_notes(db, "acme robotics", now=at(monday, 11, 0))["state"] == "saved"
        assert db.query(StandupNote).count() == 1
        saturday = work.todays_notes(db, "acme robotics", now=at(saturday_after, 11, 0))
        assert saturday["state"] == "draft", "no standup on a weekend"
    monkey_days = ["mon", "tue", "wed", "thu", "fri", "sat"]
    s.standup_weekdays, original = monkey_days, s.standup_weekdays
    try:
        with session() as db:
            t = work.todays_notes(db, "acme robotics", now=at(saturday_after, 11, 0))
            assert t["state"] == "frozen", "Saturday made a standup day by the settings"
    finally:
        s.standup_weekdays = original


def test_the_standup_limits_are_settings(s, monkeypatch):
    tz = _tz(s)
    d = (datetime.now(tz) - timedelta(days=1)).date()
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics")
        for i in range(5):
            work.record(
                db, "billing-api", tracker_id=f"ABC-{i}", state="done", source="x", at=d.isoformat()
            )
    with session() as db:
        y = work.draft(db, "acme robotics", d + timedelta(days=1))["yesterday"]
        assert y.count("(done)") == 3, "the summary names at most standup_yesterday others"
        monkeypatch.setattr(s, "standup_yesterday", 1)
        y = work.draft(db, "acme robotics", d + timedelta(days=1))["yesterday"]
        assert y.count("(done)") == 1


def test_the_standup_names_the_tickets_with_the_most_time_yesterday(s):
    from ledger import timetrack

    tz = _tz(s)
    d = (datetime.now(tz) - timedelta(days=1)).date()

    def at(h):
        return datetime.combine(d, datetime.min.time(), tzinfo=tz).replace(hour=h)

    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics")
        work.record(
            db,
            "billing-api",
            tracker_id="ABC-1",
            state="in progress",
            source="x",
            title="Production deploy",
            at=d.isoformat(),
        )
        timetrack.add_entry(db, "billing-api", at(9), at(12), "ABC-1")
        timetrack.add_entry(db, "billing-api", at(13), at(13) + timedelta(minutes=40), "ABC-2")
    with session() as db:
        out = work.draft(db, "acme robotics", d + timedelta(days=1))
    assert out["yesterday"] == (
        "**Most of yesterday went to Production deploy.** I also worked on ABC-2."
    )
    assert "ABC-1 Production deploy: in progress, about 3 hours." in out["details"]
    assert out["details"].splitlines()[-1].startswith("Time: about 4 hours in all"), out["details"]


def test_the_same_ticket_id_in_two_projects_stays_two_rows():
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics")
        service.add_project(db, "mobile-app", client="Acme Robotics")
        work.record(db, "billing-api", tracker_id="ABC-1", state="in review", source="x")
        work.record(db, "mobile-app", tracker_id="ABC-1", state="blocked", source="x")
        rows = work.tickets(db, [service.find(db, n).id for n in ("billing-api", "mobile-app")])
    assert sorted((t["project"], t["state"]) for t in rows) == [
        ("billing-api", "in review"),
        ("mobile-app", "blocked"),
    ]


def test_the_standup_says_what_happened_not_ticket_states(s, monkeypatch):
    """Sessions say what changed in one sentence, and each ticket's real next step: the draft
    is made of those, not 'sent to review' or 'follow up on the review'."""
    from datetime import UTC, datetime, timedelta
    from zoneinfo import ZoneInfo

    from ledger import service, work
    from ledger.db import session

    tz = ZoneInfo(s.timezone)
    today = datetime.now(tz).date()
    yday = today - timedelta(days=1)
    t = datetime.combine(yday, datetime.min.time(), tzinfo=tz).replace(hour=11)
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        work.record(
            db,
            "billing-api",
            tracker_id="ACME-1",
            state="in review",
            source="mcp",
            title="Retry webhooks",
            at=t.isoformat(),
            update="Webhooks now retry three times with backoff; the PR is up",
            next_step="Merge once the payments team approves",
        )
        work.record(
            db,
            "billing-api",
            tracker_id="ACME-2",
            state="blocked",
            source="mcp",
            title="Invoice rounding",
            at=(t + timedelta(hours=1)).isoformat(),
            update="Waiting on finance to choose the rounding rule",
        )
        work.record(
            db,
            "billing-api",
            tracker_id="ACME-3",
            state="in progress",
            source="mcp",
            title="Nightly export",
            at=(t + timedelta(hours=2)).isoformat(),
            update="The export runs end to end on staging",
            next_step="Add the retry for partial failures",
        )
        d = work.draft(db, "Acme Robotics", today)
    assert d["yesterday"].startswith(
        "**Retry webhooks: sent to review.** Webhooks now retry three times with backoff."
    ), d["yesterday"]
    assert "**Nightly export: add the retry for partial failures.**" in d["today"], d["today"]
    assert "Waiting on finance to choose the rounding rule." in d["blockers"]
    assert "nightly export" in d["yesterday"].lower() or "Nightly export" in d["details"]
    assert "The export runs end to end on staging" in d["details"], "for questions"
    for canned in ("follow up on the review", "keep going", "is blocked"):
        assert canned not in (d["today"] + d["blockers"]), canned
    with session() as db:
        monkeypatch.setattr(s, "free_text_allowed", ["standup_notes"])
        try:
            work.record(
                db, "billing-api", tracker_id="ACME-4", state="started", source="mcp", update="x"
            )
            raise AssertionError("updates off should refuse")
        except service.WriteRefused:
            pass
    _ = UTC


def test_restating_a_ticket_is_not_a_move_and_the_fallback_draft_stays_short(s):
    """A session re-recording tickets in the state they're already in (e.g. adding updates on a
    Sunday) doesn't make that a standup day full of wins; each line is one short clause; a
    blocked ticket is said once, under Blockers."""
    from datetime import timedelta
    from zoneinfo import ZoneInfo

    from ledger import service, work
    from ledger.db import session

    tz = ZoneInfo(s.timezone)
    today = datetime.now(tz).date()
    friday = today - timedelta(days=3)
    t = datetime.combine(friday, datetime.min.time(), tzinfo=tz).replace(hour=11)
    long = (
        "Webhooks now retry three times with backoff and the dead-letter queue keeps what "
        "still fails; the PR is up and the payments team is reviewing it this afternoon"
    )
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        work.record(
            db,
            "billing-api",
            tracker_id="ACME-1",
            state="started",
            source="mcp",
            title="Retry webhooks",
            at=(t - timedelta(days=1)).isoformat(),
        )
        work.record(
            db,
            "billing-api",
            tracker_id="ACME-1",
            state="in review",
            source="mcp",
            at=t.isoformat(),
            update=long,
        )
        work.record(
            db,
            "billing-api",
            tracker_id="ACME-2",
            state="blocked",
            source="mcp",
            title="Invoice rounding",
            at=t.isoformat(),
            update="Waiting on finance to pick the rounding rule",
        )
        # Yesterday a session re-recorded both, unchanged, with fresh updates.
        y = (datetime.now(tz) - timedelta(days=1)).replace(hour=12)
        work.record(
            db,
            "billing-api",
            tracker_id="ACME-1",
            state="in review",
            source="mcp",
            at=y.isoformat(),
            update="Still in review",
        )
        work.record(
            db,
            "billing-api",
            tracker_id="ACME-2",
            state="blocked",
            source="mcp",
            at=y.isoformat(),
            update="Still waiting on finance",
        )
        facts = work.standup(db, "Acme Robotics", today)
        d = work.draft(db, "Acme Robotics", today)
    assert facts["day"] == friday.isoformat(), "the last day something really changed"
    assert [m["tracker_id"] for m in facts["moved"]] == ["ACME-1", "ACME-2"]
    assert "Webhooks now retry three times with backoff" in d["yesterday"]
    assert len(d["yesterday"]) < 200, d["yesterday"]
    assert "Invoice rounding" not in d["yesterday"] and d["blockers"] != "None."
    assert "ACME-2" in d["details"]


def test_no_standup_is_saved_for_a_client_without_one(s):
    """Past the cutoff on a weekday, the draft is saved as the day's notes only for a client with
    standups (tickets, or standup days of its own), never for one without."""
    from datetime import timedelta
    from zoneinfo import ZoneInfo

    from ledger import service, work
    from ledger.db import session

    tz = ZoneInfo(s.timezone)
    monday = datetime.now(tz).date()
    monday -= timedelta(days=monday.weekday())
    after_cutoff = datetime.combine(monday, datetime.min.time(), tzinfo=tz).replace(hour=15)
    with session() as db:
        service.add_project(db, "site", client="Home Lab", dirs=["site"])
        service.add_project(db, "api", client="Acme Robotics", dirs=["api"])
        work.record(
            db,
            "api",
            tracker_id="ACME-1",
            state="started",
            source="mcp",
            at=(after_cutoff - timedelta(days=3)).isoformat(),
        )
        db.commit()
        assert not work.has_standup(db, "Home Lab") and work.has_standup(db, "Acme Robotics")
        assert work.todays_notes(db, "Home Lab", after_cutoff)["state"] == "draft"
        assert work.todays_notes(db, "Acme Robotics", after_cutoff)["state"] == "frozen"
        service.set_standup_days(db, "Home Lab", ["mon"], source="test")
        assert work.has_standup(db, "Home Lab")


def test_approved_and_stacked_tickets(s, board):
    """An approved ticket is suggested for merging; a ticket merged into another's branch waits
    on it and is done when the parent is (and its own children after it)."""
    from ledger import service, work
    from ledger.db import session

    with session() as db:
        service.add_project(db, "api", client="Acme Robotics", dirs=["api"])

        def rec(tid, st, **kw):
            return work.record(db, "api", tracker_id=tid, state=st, source="mcp", **kw)

        rec("ACME-10", "in review", title="Retry webhooks")
        rec("ACME-12", "merged into parent", parent="ACME-10", title="Back off on failures")
        rec("ACME-14", "merged into parent", parent="ACME-12", title="Log the retries")
        rec("ACME-20", "approved", title="Invoice CSV export")
        db.commit()
        with pytest.raises(service.WriteRefused):
            rec("ACME-30", "merged into parent")  # needs its parent
        with pytest.raises(service.WriteRefused):
            rec("ACME-31", "in review", parent="ACME-10")
    page = board.get("/?client=Acme+Robotics").text
    assert "Approved: merge it" in page and "merged into ACME-10" in page
    assert "Waits on ACME-10" in page
    with session() as db:
        work.record(db, "api", tracker_id="ACME-10", state="done", source="mcp")
        db.commit()
        states = {
            t["tracker_id"]: t["state"] for t in work.tickets(db, [service.find(db, "api").id])
        }
    assert states["ACME-12"] == "done" and states["ACME-14"] == "done", states
    assert states["ACME-20"] == "approved"


def test_shortened_titles_cut_at_a_comma():
    from ledger.rules import short_title

    assert short_title("Prod login nodes: shared host keys, node names and certs") == (
        "Prod login nodes: shared host keys"
    )


def test_an_empty_draft_is_not_saved_at_the_cutoff(s):
    """A client with a standup but nothing to say (no wins, moves, plans or blockers) keeps a
    live draft past the cutoff instead of saving notes that only say "None."."""
    from datetime import timedelta
    from zoneinfo import ZoneInfo

    from ledger import service, work
    from ledger.db import session

    tz = ZoneInfo(s.timezone)
    monday = datetime.now(tz).date()
    monday -= timedelta(days=monday.weekday())
    after_cutoff = datetime.combine(monday, datetime.min.time(), tzinfo=tz).replace(hour=15)
    with session() as db:
        service.add_project(db, "site", client="Home Lab", dirs=["site"])
        service.set_standup_days(db, "Home Lab", ["mon"], source="test")
        db.commit()
        assert work.has_standup(db, "Home Lab")
        assert work.todays_notes(db, "Home Lab", after_cutoff)["state"] == "draft"


def test_a_client_meeting_time_is_its_cutoff(s):
    """A client's own meeting time is when its draft becomes the day's notes; others keep the
    instance's cutoff."""
    from datetime import timedelta
    from zoneinfo import ZoneInfo

    from ledger import service, work
    from ledger.db import session

    tz = ZoneInfo(s.timezone)
    monday = datetime.now(tz).date()
    monday -= timedelta(days=monday.weekday())

    def at(h, m=0):
        return datetime.combine(monday, datetime.min.time(), tzinfo=tz).replace(hour=h, minute=m)

    with session() as db:
        service.add_project(db, "api", client="Acme Robotics", dirs=["api"])
        work.record(
            db,
            "api",
            tracker_id="ACME-1",
            state="started",
            source="mcp",
            at=(at(9) - timedelta(days=3)).isoformat(),
        )
        service.set_standup_days(db, "Acme Robotics", ["mon", "fri"], source="test", time="9:00")
        db.commit()
        assert service.standup_schedule(db, "Acme Robotics")["time"] == "09:00"
        assert work.cutoff(monday, db, "Acme Robotics") == at(9)
        assert work.todays_notes(db, "Acme Robotics", at(8, 59))["state"] == "draft"
        n = work.todays_notes(db, "Acme Robotics", at(9, 1))
        assert n["state"] == "frozen" and n["notes"].saved_by == "ledger (draft at 09:00)"
        with pytest.raises(service.WriteRefused):
            service.set_standup_days(db, "Acme Robotics", ["mon"], source="test", time="25:00")


def test_the_draft_says_why_a_ticket_is_blocked_and_reads_cleanly(s):
    """A blocked ticket's line is why it was blocked (said when it became blocked), not a later
    update about something else; titles read as what was being done; the notes for questions
    have one clean sentence per ticket."""
    from ledger import timetrack

    tz = _tz(s)
    d = (datetime.now(tz) - timedelta(days=1)).date()

    def at(h):
        return datetime.combine(d, datetime.min.time(), tzinfo=tz).replace(hour=h)

    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics")
        work.record(
            db,
            "billing-api",
            tracker_id="ABC-1",
            state="in progress",
            source="x",
            title="Enable retries for webhooks",
            at=d.isoformat(),
            update="Retries work on staging.",
            next_step="Open the PR.",
        )
        work.record(
            db,
            "billing-api",
            tracker_id="ABC-2",
            state="blocked",
            source="x",
            title="Invoice rounding",
            at=(at(10)).isoformat(),
            update="Waiting on finance to choose the rule",
        )
        work.record(
            db,
            "billing-api",
            tracker_id="ABC-2",
            state="blocked",
            source="x",
            at=(at(15)).isoformat(),
            update="Finance said maybe next week",
        )
        timetrack.add_entry(db, "billing-api", at(9), at(12), "ABC-1")
    with session() as db:
        out = work.draft(db, "acme robotics", d + timedelta(days=1))
    assert out["yesterday"].startswith(
        "**Most of yesterday went to enabling retries for webhooks.**"
    )
    assert out["blockers"].startswith(
        "**Blocked: Invoice rounding (ABC-2).** Waiting on finance to choose the rule. "
        "Blocked since "
    )
    line = "ABC-2 Invoice rounding: blocked. Waiting on finance to choose the rule."
    assert line in out["details"]
    assert "Blocked on" not in out["details"]
    assert ".;" not in out["details"] and ".." not in out["details"], out["details"]
    line = (
        "ABC-1 Enable retries for webhooks: in progress, about 3 hours. "
        "Retries work on staging. Next: open the PR."
    )
    assert line in out["details"], out["details"]


def test_a_blocker_keeps_who_it_waits_on_and_prose_only_if_allowed(s, monkeypatch):
    """#73: on a blocked ticket, who it waits on (a role) and since when are always kept; what
    unblocks it, what happens meanwhile and the ask are prose, kept only if "blockers" is
    allowed. They stay with the ticket while it's blocked."""
    tz = _tz(s)
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics")
        with pytest.raises(service.WriteRefused, match="go with"):
            work.record(
                db, "billing-api", tracker_id="ABC-7", state="in progress", source="x",
                waiting_on="the platform lead",
            )  # fmt: skip
        with pytest.raises(service.WriteRefused, match="add 'blockers'"):
            work.record(
                db, "billing-api", tracker_id="ABC-7", state="blocked", source="x",
                waiting_on="the platform lead", ask="Can the role be created today?",
            )  # fmt: skip
        since = datetime.now(tz).replace(microsecond=0) - timedelta(hours=3)
        work.record(
            db, "billing-api", tracker_id="ABC-7", state="blocked", source="x",
            update="The export needs read access to the reporting database",
            waiting_on="the platform lead", since=since.isoformat(),
        )  # fmt: skip
        p = service.projects(db)[0]
        b = work.blocker(db, p.id, "ABC-7")
        assert b == {"waiting_on": "the platform lead", "since": since}
    monkeypatch.setattr(s, "free_text_allowed", [*s.free_text_allowed, "blockers"])
    with session() as db:
        work.record(
            db, "billing-api", tracker_id="ABC-7", state="blocked", source="x",
            unblocks_when="the read-only role exists",
            meanwhile="the export runs against a copy", ask="Can the role be created today?",
        )  # fmt: skip
        p = service.projects(db)[0]
        b = work.blocker(db, p.id, "ABC-7")
        assert b["waiting_on"] == "the platform lead" and b["since"] == since  # kept
        assert b["ask"] == "Can the role be created today?"
        work.record(db, "billing-api", tracker_id="ABC-7", state="in progress", source="x")
        assert work.blocker(db, p.id, "ABC-7") is None  # cleared once it moves on
        with pytest.raises(service.WriteRefused, match="future"):
            work.record(
                db, "billing-api", tracker_id="ABC-7", state="blocked", source="x",
                since=(datetime.now(tz) + timedelta(days=1)).isoformat(),
            )  # fmt: skip


def test_standup_notes_are_grouped_by_where_work_stands(s, monkeypatch):
    """#73: merged, waiting on review, on re-approval, on another PR, blocked (in full) and in
    progress, in the facts sessions write from and in the draft."""
    monkeypatch.setattr(s, "free_text_allowed", [*s.free_text_allowed, "blockers"])
    tz = _tz(s)
    d = (datetime.now(tz) - timedelta(days=1)).date()

    def at(h, m=0):
        return datetime.combine(d, datetime.min.time(), tzinfo=tz).replace(hour=h, minute=m)

    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics")
        for tid, title, states, update in [
            ("ACME-40", "Webhook retries", ["in review", "done"], "No more pileups"),
            ("ACME-41", "Faster exports", ["in review"], "Exports finish in seconds"),
            ("ACME-42", "Retry limits", ["needs re-approval"], "Limits are per customer now"),
            ("ACME-43", "Retry dashboard", ["waiting on PR"], "Goes up once ACME-42 merges"),
            ("ACME-44", "Invoice export", ["in progress"], "Invoices export to the ledger"),
        ]:  # fmt: skip
            for i, st in enumerate(states):
                work.record(
                    db, "billing-api", tracker_id=tid, state=st, source="x", title=title,
                    update=update, at=at(9 + i).isoformat(),
                )  # fmt: skip
        work.record(
            db, "billing-api", tracker_id="ACME-57", state="blocked", source="x",
            title="Billing export", at=at(15, 40).isoformat(),
            update="The export needs read access to the reporting database",
            waiting_on="the platform lead", unblocks_when="the read-only role exists",
            meanwhile="the export runs against a copy", ask="can the role be created today?",
        )  # fmt: skip
    with session() as db:
        facts = work.standup(db, "acme robotics", d + timedelta(days=1))
        stands = {
            g: [i["tracker_id"] for i in items] for g, items in facts["where_things_stand"].items()
        }
        assert stands == {
            "merged": ["ACME-40"],
            "in_review": ["ACME-41"],
            "needs_reapproval": ["ACME-42"],
            "waiting_on_pr": ["ACME-43"],
            "blocked": ["ACME-57"],
            "in_progress": ["ACME-44"],
        }
        (b,) = facts["where_things_stand"]["blocked"]
        assert b["blocker"]["waiting_on"] == "the platform lead"
        assert b["blocker"]["since"].endswith("3:40 PM")
        out = work.draft(db, "acme robotics", d + timedelta(days=1))
    day = f"{at(15, 40):%a}"
    assert out["blockers"] == (
        "**Blocked: Billing export (ACME-57).** The export needs read access to the reporting "
        f"database. Waiting on the platform lead since {day} 3:40 PM. Unblocks when the read-only "
        "role exists. Meanwhile the export runs against a copy. Ask: Can the role be created today?"
    )
    heads = [x for x in out["details"].splitlines() if not x.startswith("- ")]
    assert heads[:6] == [
        "Merged:",
        "Waiting on review:",
        "Waiting on re-approval:",
        "Waiting on another PR:",
        "Blocked:",
        "In progress:",
    ], out["details"]
    assert "- ACME-42 Retry limits: needs re-approval." in out["details"]


def test_standup_drafts_say_a_blocker_once_and_keep_what_follows_a_colon(s, monkeypatch):
    """#97: a blocked ticket's note and its waiting_on say "waiting on" once, and its notes line
    doesn't repeat "blocked". #98: a note isn't cut at a colon, where its point usually is."""
    monkeypatch.setattr(s, "free_text_allowed", [*s.free_text_allowed, "blockers"])
    from ledger.rules import first_clause

    note = "Approved, then changed after review: the tech lead has to approve it again"
    assert first_clause(note) == note + "."
    tz = _tz(s)
    d = (datetime.now(tz) - timedelta(days=1)).date()

    def at(h, m=0):
        return datetime.combine(d, datetime.min.time(), tzinfo=tz).replace(hour=h, minute=m)

    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics")
        work.record(
            db, "billing-api", tracker_id="ACME-42", state="needs re-approval", source="x",
            title="Retry limits", at=at(10).isoformat(), update=note,
        )  # fmt: skip
        work.record(
            db, "billing-api", tracker_id="ACME-51", state="blocked", source="x",
            title="Invoice rounding", at=at(14).isoformat(),
            update="Waiting on whether rounding follows the customer's currency",
            waiting_on="the finance lead",
        )  # fmt: skip
        out = work.draft(db, "acme robotics", d + timedelta(days=1))
    day = f"{at(14):%a}"
    assert out["blockers"] == (
        f"**Blocked: Invoice rounding (ACME-51).** Waiting on the finance lead since {day} "
        "2:00 PM: whether rounding follows the customer's currency."
    )
    assert (
        "- ACME-51 Invoice rounding: blocked. Waiting on whether rounding follows the customer's "
        "currency." in out["details"]
    )
    assert f"- ACME-42 Retry limits: needs re-approval. {note}." in out["details"]
