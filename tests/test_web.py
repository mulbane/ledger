"""The board's pages and forms, the Settings page, and MCP over HTTP."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select

from ledger import config, service, tokens, work
from ledger.config import settings
from ledger.db import session
from ledger.models import ApiToken


def test_projects_pages_and_the_owners_settings_form(board, stranger):
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        service.add_project(db, "data-pipeline", client="Globex", priority=2)
        work.record(db, "billing-api", tracker_id="ABC-7", state="in review", source="mcp")
    home = board.get("/").text
    assert "Acme Robotics" in home and "ABC-7" in home and "in review" in home
    assert "<title>Ledger</title>" in home
    projects = board.get("/projects?client=acme robotics").text
    assert "billing-api" in projects and "data-pipeline" not in projects and "P3" in projects
    page = board.get("/projects/billing-api").text
    assert "ABC-7" in page and "billing-api" in page
    assert 'href="/standups?client=Acme%20Robotics"' in page, "the navigation keeps the client"
    form = {"client": "Acme Robotics Inc", "dirs": "billing-api, billing-tools", "priority": "2"}
    assert stranger.post("/projects/billing-api/settings", data=form).status_code == 403
    evil = {"origin": "https://elsewhere.example"}
    assert board.post("/projects/billing-api/settings", data=form, headers=evil).status_code == 403
    r = board.post("/projects/billing-api/settings", data=form, follow_redirects=False)
    assert r.status_code == 303 and "Saved" in r.headers["location"]
    with session() as db:
        p = service.find(db, "billing-api")
        assert p.client == "Acme Robotics Inc" and p.dirs == ["billing-api", "billing-tools"]
        assert p.priority == 2
    bad = {**form, "next_step": "account 123456789012"}
    r = board.post("/projects/billing-api/settings", data=bad, follow_redirects=False)
    assert "12-digit" in r.headers["location"]
    assert board.get("/projects/nope").status_code == 404


def test_an_empty_board_says_how_to_start(board):
    page = board.get("/").text
    assert "No projects yet" in page and "/projects#add" in page and "/settings#connect" in page
    for path in (
        "/projects",
        "/standups",
        "/time",
        "/week",
        "/settings",
        "/connect",
        "/healthz",
    ):
        assert board.get(path).status_code == 200, path


def test_the_settings_page_shows_every_setting_and_where_it_came_from(board, monkeypatch):
    monkeypatch.setenv("LEDGER_IDLE_MINUTES", "25")
    page = board.get("/settings").text
    for name in config.Settings.model_fields:
        assert f"<code>{name}</code>" in page, name
    rows = {r["name"]: r for r in config.effective(config.Settings())}
    assert rows["idle_minutes"] == {"name": "idle_minutes", "value": "25", "source": "environment"}
    assert rows["round_minutes"]["source"] == "default"


def test_settings_from_a_toml_file_and_the_environment(tmp_path, monkeypatch):
    f = tmp_path / "ledger.toml"
    f.write_text('title = "Team Ledger"\nidle_minutes = 30\nstandup_weekdays = ["mon", "wed"]\n')
    monkeypatch.setenv("LEDGER_CONFIG", str(f))
    monkeypatch.setenv("LEDGER_IDLE_MINUTES", "10")
    s = config.Settings()
    assert s.title == "Team Ledger" and s.idle_minutes == 10, "the environment wins"
    assert s.weekday_numbers() == {0, 2}
    rows = {r["name"]: r["source"] for r in config.effective(s)}
    assert rows["title"] == "ledger.toml" and rows["idle_minutes"] == "environment"


def test_secrets_are_masked_on_the_settings_page(board, monkeypatch):
    monkeypatch.setenv("LEDGER_API_TOKEN", "boot-token-value-123")
    monkeypatch.setenv("LEDGER_OIDC_CLIENT_SECRET", "client-secret-value-456")
    monkeypatch.setenv("LEDGER_SESSION_SECRET", "session-secret-value-789")
    s = config.Settings(database_url="postgresql+psycopg://ledger:db-pass-value@db:5432/ledger")
    rows = {r["name"]: r["value"] for r in config.effective(s)}
    assert rows["api_token"] == rows["oidc_client_secret"] == rows["session_secret"] == "********"
    assert (
        "db-pass-value" not in rows["database_url"] and "ledger:***@db:5432" in rows["database_url"]
    )
    assert config.mask("api_token", "") == "(not set)"
    monkeypatch.setattr(config, "settings", lambda: s)
    page = board.get("/settings").text
    for secret in ("boot-token-value-123", "client-secret-value-456", "session-secret-value-789"):
        assert secret not in page
    assert "db-pass-value" not in page


def test_oidc_mode_sends_the_board_to_sign_in_but_not_the_machine_endpoints(s, monkeypatch, board):
    monkeypatch.setattr(s, "auth_mode", "oidc")
    assert board.get("/").status_code == 503, "on but not configured: fails closed"
    monkeypatch.setattr(s, "oidc_issuer", "https://id.example.com")
    monkeypatch.setattr(s, "oidc_client_id", "ledger")
    monkeypatch.setattr(s, "oidc_client_secret", "x")
    monkeypatch.setattr(s, "session_secret", "y")
    r = board.get("/projects", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"].startswith("/login")
    r = board.get("/login", follow_redirects=False)
    assert r.headers["location"].startswith("/auth/login"), "local sign-in hands over to OIDC"
    assert board.get("/healthz").status_code == 200
    assert board.post("/api/activity", json={}).status_code == 401, "token, not sign-in"


def test_tokens_are_stored_hashed_and_can_be_revoked(s, monkeypatch):
    with session() as db:
        row, token = tokens.new(db, "laptop")
        tid = row.id
        assert token not in (row.token_hash, row.prefix) and token.startswith(row.prefix)
    assert tokens.valid(token) and not tokens.valid("ldg_nope") and not tokens.valid("")
    with session() as db:
        tokens.revoke(db, tid)
    assert not tokens.valid(token)
    monkeypatch.setattr(s, "api_token", "bootstrap-123")
    assert tokens.valid("bootstrap-123") and not tokens.valid("bootstrap-12")


def _rpc(client, token, method, params=None, id=1):
    headers = {"accept": "application/json, text/event-stream", "content-type": "application/json"}
    if token:
        headers["authorization"] = f"Bearer {token}"
    body = {"jsonrpc": "2.0", "id": id, "method": method, "params": params or {}}
    return client.post("/mcp", json=body, headers=headers)


def test_mcp_over_http_needs_a_token_and_records_handoffs(board):
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics")
        _, token = tokens.new(db, "session")
    assert _rpc(board, None, "tools/list").status_code == 401
    init = _rpc(
        board,
        token,
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "0"},
        },
    )
    assert init.status_code == 200, init.text
    listed = _rpc(board, token, "tools/list", id=2).json()
    names = {t["name"] for t in listed["result"]["tools"]}
    assert {
        "list_projects",
        "project_brief",
        "record_handoff",
        "set_next_step",
        "standup",
        "save_standup",
        "settle_day",
        "propose_person",
        "confirm_person",
        "record_decision",
        "mark_posted",
        "drop_decision",
        "record_question",
        "answer_question",
        "record_change",
        "settle_change",
        "session_update",
        "save_session_update",
        "time_day",
        "time_week",
        "token_use",
        "mark_entered",
        "settle_possible",
        "record_time",
        "correct_time",
        "exclude_time",
        "remove_time",
        "whats_next",
    } == names
    call = _rpc(
        board,
        token,
        "tools/call",
        {
            "name": "record_handoff",
            "arguments": {
                "project": "billing-api",
                "tracker_id": "ABC-42",
                "state": "in progress",
                "title": "Migrate billing to the new API",
            },
        },
        id=3,
    ).json()
    text = call["result"]["content"][0]["text"]
    assert '"recorded": true' in text
    refused = _rpc(
        board,
        token,
        "tools/call",
        {
            "name": "record_handoff",
            "arguments": {
                "project": "billing-api",
                "tracker_id": "ABC-42",
                "state": "done",
                "done": "wrote it all",
            },
        },
        id=4,
    ).json()
    assert "references only" in refused["result"]["content"][0]["text"]
    with session() as db:
        assert work.brief(db, "billing-api")["open_items"][0]["tracker_id"] == "ABC-42"


def test_the_standup_tool_returns_todays_draft(board):
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics")
        work.record(
            db,
            "billing-api",
            tracker_id="ABC-1",
            state="done",
            source="x",
            at=(datetime.now(UTC) - timedelta(days=1)).isoformat(),
        )
        _, token = tokens.new(db, "session")
    out = _rpc(
        board,
        token,
        "tools/call",
        {"name": "standup", "arguments": {"client": "acme robotics"}},
    ).json()
    text = out["result"]["content"][0]["text"]
    assert "todays_notes" in text and "ABC-1" in text


def test_every_setting_is_documented():
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    example = (root / "ledger.example.toml").read_text()
    table = (root / "docs" / "configuration.md").read_text()
    for name in config.Settings.model_fields:
        assert f"# {name} = " in example or f"[{name}]" in example, name
        assert f"| `{name}` |" in table, name


def test_demo_walkthrough_fixes(board):
    """Totals under every time table; answered questions kept and shown; time without a
    ticket named by its note; real buttons; "touched" counting time, not only handoffs."""
    from zoneinfo import ZoneInfo

    from ledger import timetrack

    tz = ZoneInfo(config.settings().timezone)
    d = (datetime.now(tz) - timedelta(days=1)).date()
    t0 = datetime.combine(d, datetime.min.time(), tzinfo=tz).replace(hour=9)
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        work.record(
            db,
            "billing-api",
            tracker_id="ACME-1",
            state="in progress",
            source="mcp",
            at=(datetime.now(UTC) - timedelta(days=5)).date().isoformat(),
        )
        timetrack.add_entry(db, "billing-api", t0, t0 + timedelta(minutes=60), "ACME-1")
        timetrack.add_entry(
            db,
            "billing-api",
            t0 + timedelta(hours=2),
            t0 + timedelta(hours=2, minutes=30),
            note="Team sync",
        )
        q = work.record_question(
            db, "billing-api", text="Which currency for rounding?", source="mcp"
        )
        db.flush()
        work.answer_question(db, q.id, answer="The customer's currency", source="board")
    day = board.get(f"/time/{d.isoformat()}?client=Acme Robotics").text
    assert day.count("<span>Total</span><span>1h 30m</span>") == 3, "to enter, list and totals"
    assert "Team sync" in day and "No ticket" not in day
    assert 'class="small"' in day and 'class="quiet">Correct' not in day
    week = board.get(f"/week?of={d.isoformat()}&client=Acme Robotics").text
    assert '<span class="why">Hours</span><strong>1h 30m</strong>' in week
    assert "No ticket, 0h 30m" in week and "Team sync" in week
    assert f'href="/time/{d.isoformat()}?client=Acme%20Robotics">' in week
    page = board.get("/projects/billing-api").text
    assert "Answered questions" in page and "The customer&#39;s currency" in page
    projects = board.get("/projects?client=Acme Robotics").text
    assert "touched" in projects and "touched 5d ago" not in projects, (
        "time counts, not only handoffs"
    )
    with session() as db:
        brief = work.brief(db, "billing-api")
    assert brief["recent_answers"][0]["answer"] == "The customer's currency"


def test_pages_refuse_to_be_framed_and_say_no_sniffing(board):
    r = board.get("/settings")
    assert r.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff"


def test_export_time_as_csv_and_everything_as_json(board):
    import csv
    import io
    import json
    from zoneinfo import ZoneInfo

    from ledger import timetrack

    tz = ZoneInfo(config.settings().timezone)
    d = (datetime.now(tz) - timedelta(days=1)).date()
    t0 = datetime.combine(d, datetime.min.time(), tzinfo=tz).replace(hour=9)
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        work.record(
            db,
            "billing-api",
            tracker_id="ACME-1",
            state="in progress",
            source="mcp",
            title="Fix the invoice rounding",
        )
        timetrack.add_entry(db, "billing-api", t0, t0 + timedelta(minutes=60), "ACME-1")
        timetrack.add_entry(
            db,
            "billing-api",
            t0 + timedelta(hours=2),
            t0 + timedelta(hours=2, minutes=30),
            note="Team sync",
        )
        tokens.new(db, "laptop")

    r = board.get(f"/export/time.csv?start={d.isoformat()}&end={d.isoformat()}")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"]
    rows = list(csv.DictReader(io.StringIO(r.text)))
    assert [(x["start"], x["minutes"], x["ticket"], x["title"], x["note"]) for x in rows] == [
        ("09:00", "60", "ACME-1", "Fix the invoice rounding", ""),
        ("11:00", "30", "", "", "Team sync"),
    ]
    assert rows[0]["client"] == "Acme Robotics" and rows[0]["hours"] == "1.00"
    assert board.get("/export/time.csv?start=2026-03-10&end=2026-03-01").status_code == 400

    data = board.get("/export/ledger.json").json()
    assert {"projects", "tickets", "handoffs", "time_entries"} <= set(data["tables"])
    assert not {"users", "api_tokens", "meta", "write_log"} & set(data["tables"])
    assert data["tables"]["projects"][0]["name"] == "billing-api"
    assert "ldg_" not in json.dumps(data) and "argon2" not in json.dumps(data)

    week = board.get(f"/week?of={d.isoformat()}&client=Acme Robotics").text
    assert "/export/time.csv?start=" in week and "Download CSV" in week
    assert 'id="export"' in board.get("/settings").text


def test_pages_keep_current_the_rail_counts_what_needs_you_and_the_ticket_example(board):
    from ledger import timetrack

    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        work.record(db, "billing-api", tracker_id="ACME-9", state="in progress", source="mcp")
        work.record_decision(db, "billing-api", tracker_id="ACME-9", text="Ship it", source="mcp")
        timetrack.record(db, dir="mystery", branch="", session_id="s", event="prompt")
    for path in ("/", "/projects", "/standups", "/time"):
        assert "location.reload()" in board.get(path).text, path
    settings_page = board.get("/settings").text
    assert "location.reload()" not in settings_page, "a token shown once mustn't be reloaded away"
    assert 'aria-label="Needs you: 1 decision to post to your tracker, 1 folder not matched' in (
        settings_page
    ), "it says what the number counts"
    assert 'placeholder="ACME-9"' in board.get("/time?client=Acme Robotics").text


def test_the_bootstrap_token_is_shown_and_can_be_adopted(board, monkeypatch):
    from typer.testing import CliRunner

    from ledger.cli import app as cli

    token = "ldg_" + "b" * 40
    monkeypatch.setenv("LEDGER_API_TOKEN", token)
    config.reset()
    page = board.get("/settings").text
    assert "set by <code>LEDGER_API_TOKEN</code>" in page and token not in page
    r = CliRunner().invoke(cli, ["token", "adopt", "--name", "laptop"], input=token + "\n")
    assert r.exit_code == 0, r.output
    monkeypatch.delenv("LEDGER_API_TOKEN")
    config.reset()
    assert tokens.valid(token), "still valid once the variable is gone"
    assert "laptop" in board.get("/settings").text
    assert (
        CliRunner().invoke(cli, ["token", "adopt", "--name", "x"], input=token + "\n").exit_code
        == 1
    )


def test_today_can_go_back_a_day(board):
    from zoneinfo import ZoneInfo

    from ledger import timetrack

    tz = ZoneInfo(config.settings().timezone)
    d = (datetime.now(tz) - timedelta(days=1)).date()
    t0 = datetime.combine(d, datetime.min.time(), tzinfo=tz).replace(hour=10)
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        work.record(
            db,
            "billing-api",
            tracker_id="ACME-7",
            state="in review",
            source="mcp",
            title="Retry webhooks",
            at=t0.isoformat(),
        )
        timetrack.add_entry(db, "billing-api", t0, t0 + timedelta(minutes=45), "ACME-7")
        work.save_standup(
            db,
            "Acme Robotics",
            d,
            yesterday="Shipped the retries.",
            today="Review.",
            blockers="None.",
            source="mcp",
        )
    today_page = board.get("/?client=Acme Robotics").text
    assert f'href="/?day={d.isoformat()}&client=Acme%20Robotics"' in today_page
    past = board.get(f"/?day={d.isoformat()}&client=Acme Robotics").text
    assert "What moved" in past and "Retry webhooks" in past and "in review" in past
    assert "Shipped the retries." in past, "the saved standup"
    assert ">45m<" in past and "Today →" in past
    assert "location.reload()" not in past, "an earlier day doesn't need refreshing"


def test_all_clients_together_on_today_time_and_the_week(board):
    """#11: one day's time across clients, each row labelled, a subtotal per client and the
    grand total; standups and Toggl stay per client."""
    from zoneinfo import ZoneInfo

    import pytest

    from ledger import timetrack

    tz = ZoneInfo(config.settings().timezone)
    d = datetime.now(tz).date()
    t0 = datetime.combine(d, datetime.min.time(), tzinfo=tz).replace(hour=1)
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        service.add_project(db, "data-pipeline", client="Globex", dirs=["data-pipeline"])
        timetrack.add_entry(db, "billing-api", t0, t0 + timedelta(minutes=60), "ACME-1")
        timetrack.add_entry(
            db,
            "data-pipeline",
            t0 + timedelta(hours=2),
            t0 + timedelta(hours=2, minutes=30),
            "GLX-2",
        )
        view = timetrack.day(db, timetrack.ALL, d)
        assert view["minutes"] == 90
        assert dict(view["by_client"]) == {"Acme Robotics": 60, "Globex": 30}
        assert view["entered"] is None, "entering time is per client"
        with pytest.raises(service.WriteRefused, match="one client"):
            timetrack.mark_entered(db, timetrack.ALL, d, source="mcp")
    q = "client=All clients"
    one = board.get("/time?client=Acme Robotics").text
    assert 'client=All%20clients">All clients</a>' in one, "All in the picker"
    page = board.get(f"/time?{q}").text
    assert "Acme Robotics · billing-api" in page and "Globex · data-pipeline" in page
    assert "Not in Toggl yet" not in page and "1h 30m" in page
    assert '>Acme Robotics</span><span class="meta">1h 00m' in page
    today = board.get(f"/?{q}").text
    assert "Total today" in today and ">Globex</span>" in today and "<h2>Standup</h2>" not in today
    week = board.get(f"/week?of={d.isoformat()}&{q}").text
    assert '<span class="why">Hours</span><strong>1h 30m</strong>' in week
    assert week.count("Not in Toggl yet") == 2, "each client's card says what's in its own tracker"
    projects = board.get(f"/projects?{q}").text
    assert 'client=All%20clients">All clients</a>' not in projects, (
        "All is for Today, Time and the week"
    )


def test_all_clients_is_exactly_the_sum_of_each_client(board):
    """Switching straight from one client's session to another's must not move time between
    them in the All view: each client is computed on its own, then added up."""
    from zoneinfo import ZoneInfo

    from ledger import timetrack

    tz = ZoneInfo(config.settings().timezone)
    d = (datetime.now(tz) - timedelta(days=1)).date()
    t0 = datetime.combine(d, datetime.min.time(), tzinfo=tz).replace(hour=15)
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        service.add_project(db, "data-pipeline", client="Globex", dirs=["data-pipeline"])
        pairs = [("billing-api", "feature/acme-3-x"), ("data-pipeline", "feature/glx-4-y")] * 4
        for i, (folder, branch) in enumerate(pairs):
            at = t0 + timedelta(minutes=7 * i)
            for ev, when in (("prompt", at), ("stop", at + timedelta(minutes=1))):
                timetrack.record(
                    db, dir=folder, branch=branch, session_id=f"s{i}", event=ev, at=when
                )
        each = {c: timetrack.day(db, c, d)["minutes"] for c in ("Acme Robotics", "Globex")}
        view = timetrack.day(db, timetrack.ALL, d)
    assert view["minutes"] == sum(each.values())
    assert dict(view["by_client"]) == {c: m for c, m in each.items() if m}


def test_pages_open_on_the_last_client_picked_or_the_most_recent_work(board):
    """#14: not whichever client comes first alphabetically."""
    from ledger import timetrack

    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        service.add_project(db, "data-pipeline", client="Globex", dirs=["data-pipeline"])
        timetrack.record(db, dir="data-pipeline", branch="", session_id="s", event="prompt")
    board.cookies.clear()
    from conftest import signed_in
    from ledger.web import auth  # noqa: F401  (signed-in session cookie is re-made below)

    signed_in(board)
    home = board.get("/").text
    assert '<span class="picked">Globex</span>' in home, "the most recent work's client"
    board.get("/?client=Acme Robotics")
    assert '<span class="picked">Acme Robotics</span>' in board.get("/").text, "remembered"
    assert '<span class="picked">Acme Robotics</span>' in board.get("/time").text
    board.get("/time?client=All clients")
    assert '<span class="picked">All clients</span>' in board.get("/").text
    projects = board.get("/projects").text
    assert "All</a>" not in projects and "Acme Robotics" in projects, "All only where offered"


def test_archiving_a_client(board):
    """#12: an archived client leaves the chips, Today and Time; its projects are read-only for
    sessions; its history stays under Past clients, exportable; bringing it back restores it."""
    from typer.testing import CliRunner

    from ledger import timetrack
    from ledger.cli import app as cli

    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        service.add_project(db, "data-pipeline", client="Globex", dirs=["data-pipeline"])
        work.record(db, "data-pipeline", tracker_id="GLX-1", state="done", source="mcp")
        work.record_decision(db, "data-pipeline", tracker_id="GLX-1", text="Old", source="mcp")
    r = board.post("/clients/archive", data={"client": "Globex"}, follow_redirects=False)
    assert r.status_code == 303 and "archived" in r.headers["location"]
    with session() as db:
        assert [p.name for p in service.projects(db)] == ["billing-api"]
        import pytest

        with pytest.raises(service.WriteRefused, match="archived"):
            work.record(db, "data-pipeline", tracker_id="GLX-2", state="started", source="mcp")
        assert work.brief(db, "data-pipeline")["project"] == "data-pipeline", "reads still work"
        # Its folders stay its own: activity there isn't another client's unmatched folder.
        timetrack.record(db, dir="data-pipeline", branch="", session_id="s", event="prompt")
        assert timetrack.day(db, "Acme Robotics", date.today())["unassigned"] == {}
    with session() as db:
        work.record_decision(db, "billing-api", tracker_id="ACME-1", text="Ship", source="mcp")
    today = board.get("/").text
    assert "Globex" not in today and "Acme Robotics" in today
    assert 'aria-label="Needs you: 1 decision to post' in today, "only active clients' decisions"
    page = board.get("/projects").text
    assert "Past clients" in page and "data-pipeline" in page and "Bring back" in page
    data = board.get("/export/ledger.json?client=Globex").json()
    assert [p["name"] for p in data["tables"]["projects"]] == ["data-pipeline"]
    assert data["tables"]["handoffs"] and all(
        h["project_id"] == data["tables"]["projects"][0]["id"] for h in data["tables"]["handoffs"]
    )
    assert "Globex (archived)" in CliRunner().invoke(cli, ["client", "list"]).output
    assert CliRunner().invoke(cli, ["client", "unarchive", "Globex"]).exit_code == 0
    with session() as db:
        assert {p.name for p in service.projects(db)} == {"billing-api", "data-pipeline"}
    assert CliRunner().invoke(cli, ["client", "archive", "Nobody"]).exit_code == 1


def test_settings_open_where_they_are_used(board):
    """Each client's settings are dialogs on the pages that use them, and saving one comes back
    to the page it was opened on."""
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
    for path in (
        "/?client=Acme+Robotics",
        "/time?client=Acme+Robotics",
        "/week?client=Acme+Robotics",
        "/projects?client=Acme+Robotics",
    ):
        page = board.get(path).text
        assert 'data-dialog="dlg-client"' in page and 'id="dlg-tracker"' in page, path
    time_page = board.get("/time?client=Acme+Robotics").text
    assert 'data-dialog="dlg-tracker"' in time_page
    assert "Time tracker for Acme Robotics" not in board.get("/projects").text.split("<dialog")[0]
    r = board.post(
        "/clients/tracker",
        data={"client": "Acme Robotics", "name": "Harvest", "next": "/time?client=Acme+Robotics"},
        follow_redirects=False,
    )
    assert r.status_code == 303 and r.headers["location"].startswith(
        "/time?client=Acme+Robotics&note="
    )
    r = board.post(
        "/clients/tracker",
        data={"client": "Acme Robotics", "name": "Harvest", "next": "https://elsewhere.example"},
        follow_redirects=False,
    )
    assert r.headers["location"].startswith("/projects?"), "only paths on this site"
    assert 'id="dlg-project"' in board.get("/projects/billing-api").text


def test_sweep_fixes(board):
    """From the UI sweep: a sub-client sits under its parent in the chips; a client without
    tickets gets its projects' next steps on Today; a day copied from the tracker says the
    tracker's total first."""
    from datetime import timedelta

    from ledger import timetrack, tracker

    with session() as db:
        service.add_project(db, "site", client="Initech", dirs=["site"], next_step="Write the copy")
        service.add_project(db, "labs-app", client="Initech Labs", dirs=["labs-app"])
        service.add_project(db, "api", client="Acme Robotics", dirs=["api"])
        service.set_parent(db, "Initech Labs", "Initech", source="test")
        tracker.save(db, "Acme Robotics", name="Harvest")
        db.commit()
        d = timetrack.datetime.now().date() - timedelta(days=2)
        t = timetrack.datetime.combine(d, timetrack.datetime.min.time()).astimezone()
        timetrack.mark_entered(
            db,
            "Acme Robotics",
            d,
            source="test",
            entries=[
                {
                    "start": t.replace(hour=9).isoformat(),
                    "end": t.replace(hour=10).isoformat(),
                    "project": "API",
                    "description": "Planning",
                }
            ],
        )
        db.commit()
    page = board.get("/?client=Initech").text
    picker = page[page.index('<details class="picker">') : page.index("</details>")]
    assert picker.index(">Initech<") < picker.index("Initech Labs") and "↳" in picker
    assert "Write the copy" in page and 'href="/projects/site"' in page
    day = board.get(f"/time/{d}?client=Acme+Robotics").text
    assert "1h 00m in Harvest</strong>" in day and "Ledger's record by ticket" in day


def test_one_client_per_page_with_a_picker(board):
    """A page shows its own client only (so a screenshot of it names no other client); the
    others are in the picker; /c/<client> opens one; the count beside Today is that client's."""
    with session() as db:
        service.add_project(db, "site", client="Initech", dirs=["site"])
        service.add_project(db, "labs-app", client="Initech Labs", dirs=["labs-app"])
        service.add_project(db, "api", client="Acme Robotics", dirs=["api"])
        service.set_parent(db, "Initech Labs", "Initech", source="test")
        work.record_decision(db, "api", tracker_id="ACME-1", text="Ship it", source="test")
        db.commit()
    page = board.get("/?client=Initech").text
    header = page[page.index("<main>") :]
    assert "Acme Robotics" not in header.split('<details class="picker">')[0]
    assert 'class="picker"' in page and "↳ Initech Labs" in page and "All clients" in page
    assert 'aria-label="Needs you' not in page, "Acme's decision isn't Initech's to-do"
    assert 'aria-label="Needs you' in board.get("/?client=Acme+Robotics").text
    r = board.get("/c/initech", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/?client=Initech"
    assert board.get("/c/nobody", follow_redirects=False).status_code == 404


def test_a_parents_projects_include_its_sub_clients(board):
    with session() as db:
        service.add_project(db, "site", client="Initech", dirs=["site"])
        service.add_project(db, "labs-app", client="Initech Labs", dirs=["labs-app"])
        service.set_parent(db, "Initech Labs", "Initech", source="test")
        db.commit()
    page = board.get("/projects?client=Initech").text
    assert 'href="/projects/site"' in page and 'href="/projects/labs-app"' in page
    assert "↳ Initech Labs" in page.split('href="/projects/labs-app"')[1][:200]


def test_a_client_people_list_is_optional_and_shows_names_next_to_roles(board):
    """Off by default: notes show roles. With a list and "show names" on, the notes on the board
    show "role (Name)"; the stored notes keep roles; off again, names disappear."""
    from datetime import date as _d

    from ledger import service, work
    from ledger.db import session

    with session() as db:
        service.add_project(db, "api", client="Acme Robotics", dirs=["api"])
        work.save_standup(
            db,
            "Acme Robotics",
            _d.today(),
            yesterday="Paired with the platform owner.",
            today="Ask the team lead.",
            blockers="None.",
            source="mcp",
        )
        db.commit()
    page = board.get("/standups?client=Acme+Robotics").text
    assert "the platform owner." in page and "(Sam)" not in page
    r = board.post(
        "/clients/setup",
        data={
            "client": "Acme Robotics",
            "people": "platform owner = Sam\nteam lead = Priya",
            "show_names": "on",
            "next": "/standups?client=Acme+Robotics",
        },
    )
    assert r.status_code in (200, 303)
    page = board.get("/standups?client=Acme+Robotics").text
    assert "the platform owner (Sam)." in page and "the team lead (Priya)." in page
    with session() as db:
        listed = service.people(db, "Acme Robotics")["people"]
        assert [(x["role"], x["name"]) for x in listed] == [
            ("platform owner", "Sam"),
            ("team lead", "Priya"),
        ]
        n = work.todays_notes(db, "Acme Robotics")
        assert "(Sam)" not in (n["notes"].yesterday if n.get("notes") else ""), "stored as roles"
    board.post(
        "/clients/setup",
        data={"client": "Acme Robotics", "people": "platform owner = Sam", "next": "/"},
    )
    assert "(Sam)" not in board.get("/standups?client=Acme+Robotics").text, "show names off"


def test_the_today_page_opens_before_the_meeting_with_notes_already_saved(board, s):
    """The morning job saves notes before the meeting: the Today page still opens, and says
    when the meeting is."""
    from datetime import datetime as _dt
    from zoneinfo import ZoneInfo

    from ledger import service, work
    from ledger.db import session

    today = _dt.now(ZoneInfo(s.timezone)).date()
    with session() as db:
        service.add_project(db, "api", client="Acme Robotics", dirs=["api"])
        service.set_standup_days(
            db,
            "Acme Robotics",
            ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
            source="t",
            time="23:59",
        )
        work.save_standup(
            db,
            "Acme Robotics",
            today,
            yesterday="Shipped retries.",
            today="Docs.",
            blockers="None.",
            source="mcp",
        )
        db.commit()
    r = board.get("/?client=Acme+Robotics")
    assert r.status_code == 200 and "updates until 11:59pm" in r.text


def test_sessions_suggest_people_and_the_user_confirms(board):
    """Off by default: a session can't suggest anyone and sees no list. With "let sessions see"
    on, the brief has the list (roles, names, handles); a suggestion waits on the Today page and
    in the brief until the user says yes (board or MCP), then joins that role's entry."""
    import pytest

    from ledger import service
    from ledger.db import session

    with session() as db:
        service.add_project(db, "api", client="Acme Robotics", dirs=["api"])
        db.commit()
        with pytest.raises(service.WriteRefused, match="doesn't share"):
            service.propose_person(db, "Acme Robotics", "platform owner", "Sam", source="t")
        assert service.people_for_sessions(db, "Acme Robotics") is None
    board.post(
        "/clients/setup",
        data={
            "client": "Acme Robotics",
            "sessions": "on",
            "people": "platform owner = Sam | github: sam-k",
            "next": "/",
        },
    )
    with session() as db:
        assert service.people_for_sessions(db, "Acme Robotics")[0]["handles"] == {"github": "sam-k"}
        i = service.propose_person(
            db,
            "Acme Robotics",
            "platform owner",
            "Sam",
            {"linear": "sam@example.com"},
            source="mcp",
        )
        j = service.propose_person(db, "Acme Robotics", "team lead", "Priya", source="mcp")
        db.commit()
    page = board.get("/?client=Acme+Robotics").text
    assert "Is this right?" in page and "sam@example.com" in page
    board.post(
        "/clients/people/confirm",
        data={"client": "Acme Robotics", "id": str(i), "action": "keep", "next": "/"},
    )
    with session() as db:
        assert service.confirm_person(db, "Acme Robotics", j, False, source="mcp") == "dropped"
        db.commit()
        (sam,) = service.people_for_sessions(db, "Acme Robotics")
    assert sam["handles"] == {"github": "sam-k", "linear": "sam@example.com"}
    assert sam["status"] == "confirmed"
    assert "Is this right?" not in board.get("/?client=Acme+Robotics").text


def test_the_people_page_shows_who_is_who_only_for_clients_with_a_list(board):
    """No list: no People link. With one: name, role, handles on any service, the note, and
    the open questions asked of that role."""
    from ledger import service, work
    from ledger.db import session

    with session() as db:
        service.add_project(db, "api", client="Acme Robotics", dirs=["api"])
        work.record_question(
            db, "api", text="Which rounding rule?", ask="the finance lead", source="mcp"
        )
        db.commit()
    assert 'href="/people' not in board.get("/?client=Acme+Robotics").text
    board.post(
        "/clients/setup",
        data={
            "client": "Acme Robotics",
            "people": (
                "finance lead = Dana | slack: @dana | linear: dana@example.com"
                " | note: owns invoicing"
            ),
            "next": "/",
        },
    )
    assert 'href="/people' in board.get("/?client=Acme+Robotics").text
    page = board.get("/people?client=Acme+Robotics").text
    for bit in (
        "Dana",
        "finance lead",
        "slack",
        "@dana",
        "dana@example.com",
        "owns invoicing",
        "Which rounding rule?",
    ):
        assert bit in page, bit
    board.post(
        "/clients/setup",
        data={
            "client": "Acme Robotics",
            "show_names": "on",
            "next": "/",
            "people": "finance lead = Dana | slack: @dana",
        },
    )
    assert "ask the finance lead (Dana)" in board.get("/projects/api").text


def test_a_fresh_database_can_be_asked_its_sign_in_mode(tmp_path, monkeypatch):
    """Serving starts by checking the sign-in mode, which reads settings from the database: on
    a brand-new database (no tables yet) that must not fail. It did from 0.2.0 to 0.3.4, so a
    fresh install never started."""
    from ledger import db as dbmod
    from ledger import sso
    from ledger.config import settings
    from ledger.web import auth

    monkeypatch.setattr(settings(), "database_url", f"sqlite:///{tmp_path}/fresh.db")
    monkeypatch.setattr(dbmod, "_engine", None, raising=False)
    monkeypatch.setattr(dbmod, "_Session", None, raising=False)
    sso.forget()
    assert auth.mode() in ("local", "oidc", "none")
    auth.check_bind("0.0.0.0") if auth.mode() != "none" else None
    sso.forget()


def test_the_number_and_the_card_show_the_same_things_and_each_can_be_settled(board):
    """The number beside Today says what it counts and links to the card, which lists all of it:
    the decision in full, time suggested weeks ago, people a session suggested. Settling them
    clears the number."""
    from ledger import timetrack

    old = datetime.now(UTC) - timedelta(days=20)
    with session() as db:
        service.add_project(db, "api", client="Acme Robotics", dirs=["api"])
        work.record_decision(db, "api", tracker_id="ACME-9", text="Ship it on Friday", source="mcp")
        timetrack.propose(db, "api", old, old + timedelta(minutes=30), None, "Design review")
        service.set_people(db, "Acme Robotics", "", False, sessions=True, source="board")
        service.propose_person(db, "Acme Robotics", "tech lead", "Sam", source="mcp")
    url = "/?client=Acme+Robotics"
    page = board.get(url).text
    assert (
        'aria-label="Needs you: 1 decision to post to your tracker, 1 suggested time entry to keep '
        'or drop, 1 suggested person to confirm">3<'
    ) in page
    assert 'href="/?client=Acme%20Robotics#needs-you"' in page and 'id="needs-you"' in page
    card = page[page.index('id="needs-you"') : page.index("<h2>Next</h2>")]
    assert "Ship it on Friday" in card and "1 suggested time entry" in card and "tech lead" in card
    day = old.astimezone(ZoneInfo(settings().timezone)).date()
    assert f"/time/{day}?client=" in card, "straight to the day it's on"
    with session() as db:
        (d,) = work.unposted(db, [service.find(db, "api").id])
    board.post(f"/decisions/{d['id']}/posted", data={"next": url})
    page = board.get(url).text
    assert "Ship it on Friday" not in page and "decision to post" not in page


def test_the_users_clicks_work_past_the_sessions_limit_and_today_says_what_happened(
    board, monkeypatch
):
    """The hourly limit is for sessions. In a busy hour the user's own buttons still work, and
    the Today page shows the message, also when something was refused."""
    with session() as db:
        service.add_project(db, "api", client="Acme Robotics", dirs=["api"])
        d = work.record_decision(db, "api", tracker_id="ACME-9", text="Ship it", source="mcp")
        db.flush()
        n = d.id
    monkeypatch.setattr(settings(), "writes_per_hour", 0)
    form = {"next": "/?client=Acme+Robotics"}
    page = board.post(f"/decisions/{n}/posted", data=form).text
    assert 'role="status">Marked as posted.<' in page and "Ship it" not in page
    page = board.post(f"/decisions/{n}/posted", data=form).text
    assert "already marked posted" in page, "a refusal is shown, never silent"
    for path in ("/standups", "/people", "/projects", "/projects/api", "/time", "/week"):
        assert 'role="status">Hello<' in board.get(f"{path}?client=Acme+Robotics&note=Hello").text


def test_favicon_open_without_sign_in(anonymous):
    """The tab icon loads before sign-in (the sign-in page shows it), under both names."""
    for path in ("/favicon.svg", "/favicon.ico"):
        r = anonymous.get(path, follow_redirects=False)
        assert r.status_code == 200, path
        assert r.headers["content-type"].startswith("image/svg+xml")
        assert r.text.startswith("<svg")
    page = anonymous.get("/login")
    assert '<link rel="icon" href="/favicon.svg"' in page.text


def test_every_page_links_the_favicon(board):
    assert '<link rel="icon" href="/favicon.svg"' in board.get("/").text


def test_favicon_dot_only_while_something_needs_you(board):
    """The red dot is a separate icon, linked only while the number beside Today shows."""
    plain, dotted = board.get("/favicon.svg").text, board.get("/favicon.svg?dot=1").text
    assert "<circle" not in plain and "<circle" in dotted
    assert 'href="/favicon.svg"' in board.get("/").text, "nothing waiting yet"
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
        work.record_decision(db, "billing-api", tracker_id="ACME-9", text="Ship it", source="mcp")
    assert 'href="/favicon.svg?dot=1"' in board.get("/").text


def test_every_ticket_state_has_a_badge_colour():
    """#94: every default state has its own badge style; a state's class is lower case, so
    "waiting on PR" is `waiting-on-pr`."""
    import re
    from importlib.resources import files

    from ledger.web.app import _state_class

    css = (files("ledger") / "web" / "templates" / "_style.html").read_text()
    styled = set(re.findall(r"\.st\.([a-z-]+)", css))
    assert _state_class("waiting on PR") == "waiting-on-pr"
    assert _state_class("Needs  re-approval") == "needs-re-approval"
    assert {_state_class(x) for x in settings().task_states} <= styled


def test_a_token_made_elsewhere_shows_only_its_first_four_characters(s, board, monkeypatch):
    """#95: Ledger's own tokens show `ldg_` and 6 characters; one set by LEDGER_API_TOKEN (any
    string, all of it secret) shows only its first 4, on Settings and once adopted."""
    boot = "abcdefghij-made-elsewhere-0123456789"
    monkeypatch.setattr(s, "api_token", boot)
    page = board.get("/settings").text
    assert "<code>abcd…</code>" in page and "abcdefghij" not in page
    with session() as db:
        row = tokens.adopt(db, boot, "laptop")
        _, mine = tokens.new(db, "desk")
        assert row.prefix == "abcd"
    with session() as db:  # adopted before 0.4.13, with 10 characters kept
        db.scalars(select(ApiToken).where(ApiToken.name == "laptop")).one().prefix = boot[:10]
    page = board.get("/settings").text
    assert "<code>abcd…</code>" in page and "abcdefghij" not in page
    assert f"<code>{mine[:10]}…</code>" in page
