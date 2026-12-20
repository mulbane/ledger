"""What one session did: its id on records, changes, and the end-of-session update."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from ledger import export, service, sessions, timetrack, tokens, work
from ledger.db import session
from ledger.models import Handoff, SessionUpdate

ACME = "Acme Robotics"


@pytest.fixture
def db():
    with session() as db:
        service.add_project(db, "billing-api", client=ACME, dirs=["billing-api"])
        service.add_project(db, "data-pipeline", client="Globex", dirs=["data-pipeline"])
        yield db


def _event(db, sid, kind="prompt", folder="billing-api", minutes_ago=5, branch="acme-1-x"):
    timetrack.record(
        db,
        dir=folder,
        branch=branch,
        session_id=sid,
        event=kind,
        at=datetime.now(UTC) - timedelta(minutes=minutes_ago),
    )
    db.flush()


def _handoff(db, ticket="ACME-1", state="done", sid="", project="billing-api", **kw):
    h = work.record(db, project, tracker_id=ticket, state=state, source="mcp", session_id=sid, **kw)
    db.flush()
    return h


def test_a_session_is_filled_in_only_when_there_is_no_doubt(db):
    assert _handoff(db).session_id is None  # nobody is at work
    _event(db, "one")
    assert _handoff(db).session_id == "one"
    assert _handoff(db, "GLX-1", project="data-pipeline").session_id is None  # not its project
    _event(db, "two")
    assert _handoff(db).session_id is None  # two at once: never guess
    assert _handoff(db, sid="two").session_id == "two"
    _event(db, "two", "stop", minutes_ago=1)
    assert _handoff(db).session_id == "one"  # two has finished its reply
    with pytest.raises(service.WriteRefused):
        _handoff(db, sid="not an id; really")


def test_the_record_is_one_sessions_own(db):
    _event(db, "mine", minutes_ago=50)
    _event(db, "mine", "stop", minutes_ago=1)
    _handoff(db, "ACME-1", "started", "mine", title="Retry webhooks", update="Began it.")
    _handoff(db, "ACME-1", "in review", "mine", update="Retries work.", next_step="Merge it")
    _handoff(db, "ACME-2", "done", "other", update="Not mine.")
    _handoff(db, "ACME-3", "done", update="Nobody said whose.")
    work.record_question(db, "billing-api", text="Five tries?", source="mcp", session_id="mine")
    work.record_decision(
        db, "billing-api", tracker_id="ACME-1", text="Five", source="mcp", session_id="mine"
    )
    db.flush()
    f = sessions.facts(db, "mine")
    (t,) = f["tickets"]
    assert (t["tracker_id"], t["title"], t["now"]) == ("ACME-1", "Retry webhooks", "in review")
    assert t["states"] == ["started", "in review"]
    assert t["updates"] == ["Began it.", "Retries work."]
    assert [w["tracker_id"] for w in f["waiting"]] == ["ACME-1"]
    assert f["worked_in"][0]["repo"] == "billing-api" and f["clients"] == [ACME]
    assert f["questions"][0]["question"] == "Five tries?" and not f["questions"][0]["answered"]
    assert f["decisions"][0] == {"tracker_id": "ACME-1", "decision": "Five", "posted": False}
    assert [u["tracker_id"] for u in f["recorded_without_a_session"]] == ["ACME-3"]
    assert "Not mine." not in json.dumps(f, default=str)


def test_two_clients_are_kept_apart(db):
    _handoff(db, "ACME-1", sid="both")
    _handoff(db, "GLX-1", sid="both", project="data-pipeline")
    f = sessions.facts(db, "both")
    assert f["clients"] == [ACME, "Globex"] and "one_per_client" in f
    one = sessions.facts(db, "both", "globex")
    assert [t["tracker_id"] for t in one["tickets"]] == ["GLX-1"] and "one_per_client" not in one


def test_a_ready_change_becomes_a_production_one(db):
    _handoff(db, sid="s")

    def change(kind, text, **kw):
        c = sessions.record_change(
            db, "billing-api", kind=kind, text=text, source="mcp", session_id="s", **kw
        )
        db.flush()
        return c

    a = change("ready", "The new index.", waits_on="platform owner")
    b = change("ready", "The other index.")
    change("production", "Restarted the workers.", affects="Nobody.")
    assert [c["what"] for c in work.brief(db, "billing-api")["ready_not_applied"]] == [
        "The new index.",
        "The other index.",
    ]
    assert sessions.settle_change(db, a.id, True, source="mcp", affects="Faster search.")
    assert sessions.settle_change(db, b.id, False, source="mcp") == "dropped"
    db.flush()
    f = sessions.facts(db, "s")
    assert f["ready_not_applied"] == []
    assert {(c["what"], c["affects"]) for c in f["changed_on_production"]} == {
        ("The new index.", "Faster search."),
        ("Restarted the workers.", "Nobody."),
    }
    with pytest.raises(service.WriteRefused):
        sessions.settle_change(db, a.id, True, source="mcp")
    with pytest.raises(service.WriteRefused):
        change("staging", "Something.")
    with pytest.raises(service.WriteRefused):
        change("production", "Something.", waits_on="platform owner")


def _save(db, sid="s", client=ACME, **kw):
    u = sessions.save(
        db, sid, client, **{"title": "Retries", "done": "It works.", "source": "mcp", **kw}
    )
    db.flush()
    return u


def test_saving_again_the_same_day_replaces_it(db):
    _save(db)
    u = _save(db, done="It really works.", waiting="A review by the tech lead.")
    assert len(db.scalars(select(SessionUpdate)).all()) == 1
    assert sessions.paste(u) == (
        "Retries\n\nDone:\nIt really works.\n\nWaiting:\nA review by the tech lead."
    )
    _save(db, sid="another")
    assert len(db.scalars(select(SessionUpdate)).all()) == 2
    for bad in ({"done": ""}, {"title": " "}, {"day": "soon"}, {"day": "2999-01-01"}):
        with pytest.raises(service.WriteRefused):
            _save(db, **bad)
    with pytest.raises(service.WriteRefused):
        _save(db, sid="")  # no id and nobody at work


def test_a_session_open_for_days_covers_whats_new(db):
    yesterday = datetime.now(UTC) - timedelta(days=1)
    old = _handoff(db, "ACME-1", sid="s", update="Old news.")
    old.created_at = yesterday - timedelta(hours=1)
    u = _save(db, day=(sessions._today() - timedelta(days=1)).isoformat())
    u.saved_at = yesterday
    _handoff(db, "ACME-2", sid="s", update="New today.")
    f = sessions.facts(db, "s")
    assert [t["tracker_id"] for t in f["tickets"]] == ["ACME-2"]
    assert f["previous_updates"][0]["text"].startswith("Retries") and f["since"] == yesterday
    _save(db)  # today's own update doesn't empty today's record
    assert [t["tracker_id"] for t in sessions.facts(db, "s")["tickets"]] == ["ACME-2"]


def test_the_next_standup_builds_on_it(db):
    noon = datetime.combine(sessions._today() - timedelta(days=1), datetime.min.time())
    noon = noon.replace(hour=12, tzinfo=work._tz())
    _handoff(db, "ACME-1", sid="s", at=noon)
    _save(db, day=noon.date().isoformat())
    c = sessions.record_change(
        db, "billing-api", kind="production", text="Restarted it.", source="mcp"
    )
    c.created_at = noon
    db.flush()
    s = work.standup(db, ACME)
    assert s["session_updates"] == [
        {"day": noon.date().isoformat(), "text": sessions.paste(db.scalar(select(SessionUpdate)))}
    ]
    assert [x["what"] for x in s["changed_on_production"]] == ["Restarted it."]


def test_text_rules_are_the_same_as_elsewhere(db, s, monkeypatch):
    with pytest.raises(service.WriteRefused):
        _save(db, done="key AKIA" + "ABCDEFGHIJKLMNOP")
    monkeypatch.setattr(s, "free_text_allowed", [])
    with pytest.raises(service.WriteRefused, match="references only"):
        _save(db)
    with pytest.raises(service.WriteRefused, match="references only"):
        sessions.record_change(db, "billing-api", kind="ready", text="x", source="mcp")


def test_the_reminder(db):
    p = service.find(db, "billing-api")
    late = datetime.now(work._tz()).replace(hour=21, minute=30)
    assert sessions.reminder(db, p, "s", late) is None  # off unless set
    assert sessions.set_reminder(db, ACME, "21:00", source="cli") == (ACME, "21:00")
    assert "21:00" in sessions.reminder(db, p, "s", late)
    assert sessions.reminder(db, p, None, late) is None
    assert sessions.reminder(db, p, "s", late.replace(hour=20)) is None
    after_midnight = late.replace(hour=1) + timedelta(days=1)
    assert sessions.reminder(db, p, "s", after_midnight)
    assert sessions.reminder(db, service.find(db, "data-pipeline"), "s", late) is None
    _save(db).saved_at = late - timedelta(minutes=5)
    db.flush()
    assert sessions.reminder(db, p, "s", late) is None  # already saved one
    with pytest.raises(service.WriteRefused):
        sessions.set_reminder(db, ACME, "late", source="cli")
    sessions.set_reminder(db, ACME, "", source="cli")
    assert sessions.reminder_time(db, ACME) == ""


def test_a_child_ticket_lands_with_the_session_that_landed_the_parent(db):
    _handoff(db, "ACME-2", "merged into parent", "s", parent="ACME-1")
    _handoff(db, "ACME-1", "done", "s")
    h = db.scalar(select(Handoff).where(Handoff.tracker_id == "ACME-2", Handoff.state == "done"))
    assert h.session_id == "s"


def test_the_export_has_them(db):
    _save(db)
    _save(db, client="Globex")
    sessions.record_change(db, "billing-api", kind="ready", text="x", source="mcp")
    db.flush()
    t = export.everything(db, ACME)["tables"]
    assert [u["client"] for u in t["session_updates"]] == [ACME] and len(t["changes"]) == 1


def test_on_the_board_with_names_and_only_for_its_client(board):
    with session() as db:
        service.add_project(db, "billing-api", client=ACME, dirs=["billing-api"])
        service.add_project(db, "data-pipeline", client="Globex", dirs=["data-pipeline"])
        service.set_people(db, ACME, "tech lead = Marco", True, source="cli")
        today = sessions._today()
        before = today - timedelta(days=1)
        _save(db, waiting="A review by the tech lead.")
        _save(db, title="The day before", day=before.isoformat())
        _save(db, client="Globex", title="Nightly export")
    page = board.get("/", params={"client": ACME}).text
    assert "the tech lead (Marco)" in page and "Session updates" in page
    assert "Nightly export" not in page and "The day before" not in page
    past = board.get("/", params={"client": ACME, "day": before.isoformat()}).text
    assert "The day before" in past
    both = board.get("/", params={"client": timetrack.ALL}).text
    assert "Nightly export" in both and "A review by" in both


def test_the_reminder_is_set_on_the_board(board):
    with session() as db:
        service.add_project(db, "billing-api", client=ACME)
    form = {"client": ACME, "update_reminder": "21:15"}
    board.post("/clients/setup", data=form)
    with session() as db:
        assert sessions.reminder_time(db, ACME) == "21:15"
    assert 'name="update_reminder" type="time" value="21:15"' in (
        board.get("/", params={"client": ACME}).text
    )


def test_the_tools_end_to_end(board):
    from test_web import _rpc

    with session() as db:
        service.add_project(db, "billing-api", client=ACME)
        _, token = tokens.new(db, "session")

    def call(name, **args):
        r = _rpc(board, token, "tools/call", {"name": name, "arguments": args}).json()
        return json.loads(r["result"]["content"][0]["text"])

    assert "Say which session" in call("session_update")["error"]
    call("record_handoff", project="billing-api", tracker_id="ACME-1", state="done", session="s")
    ready = call("record_change", project="billing-api", kind="ready", what="A.", session="s")
    assert call("settle_change", id=ready["id"], applied=True)["done"] == "applied"
    f = call("session_update", session="s")
    assert f["tickets"][0]["tracker_id"] == "ACME-1" and f["changed_on_production"]
    saved = call("save_session_update", client=ACME, title="T", done="D.", session="s")
    assert saved["paste"] == "T\n\nDone:\nD."
