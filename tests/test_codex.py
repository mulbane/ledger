"""Codex as an activity source: the hook, the importer and the samples they're built on.

The fixtures in `tests/fixtures/codex/` were recorded from a real Codex (codex-cli 0.177.0) run,
then scrubbed: fake ids, the folder `billing-api`, and no prompt or reply text (placeholders
stand in for it, so a test can tell if any were sent).
"""

from __future__ import annotations

import io
import json
import shutil
import subprocess
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from ledger import service, tokens
from ledger.db import session
from ledger.models import ActivityEvent

FIXTURES = Path(__file__).parent / "fixtures" / "codex"
RECORDED_DAY = "2026-12-11"
SESSION = "00000003-0000-4000-8000-000000000003"
TEXT = ("PROMPT TEXT", "REPLY TEXT")
needs_bash = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


@pytest.fixture
def token():
    with session() as db:
        _, t = tokens.new(db, "codex")
    return t


def _importer(anonymous) -> dict:
    """The served importer, loaded as a module."""
    ns: dict = {"__name__": "ledger_codex_import"}
    exec(compile(anonymous.get("/api/time/codex-import.py").text, "ledger-import.py", "exec"), ns)
    return ns


def _recent(name: str, days_ago: int = 1) -> str:
    """A fixture with its recorded day moved to `days_ago`, inside the backfill window."""
    day = (datetime.now(UTC) - timedelta(days=days_ago)).date().isoformat()
    return (FIXTURES / name).read_text().replace(RECORDED_DAY + "T", day + "T")


def _codex_home(tmp_path, files: dict[str, str]) -> Path:
    home = tmp_path / "codex-home"
    for name, text in files.items():
        d = home / "sessions" / "2026" / "12" / "11"
        d.mkdir(parents=True, exist_ok=True)
        (d / name).write_text(text)
    return home


@pytest.fixture
def via_board(anonymous, monkeypatch):
    """Sends the importer's requests to the in-process board instead of the network."""
    sent = []

    def urlopen(req, timeout=None):
        path = req.full_url.split("localhost:8000", 1)[1]
        sent.append(req.data.decode())
        r = anonymous.post(path, content=req.data, headers=dict(req.header_items()))
        assert r.status_code == 200, r.text
        return io.BytesIO(r.content)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return sent


# ---- the samples ------------------------------------------------------------------------------


def test_the_recorded_hook_payloads_have_what_the_hook_reads():
    prompt = json.loads((FIXTURES / "hook-user-prompt-submit.json").read_text())
    stop = json.loads((FIXTURES / "hook-stop.json").read_text())
    for d, event in ((prompt, "UserPromptSubmit"), (stop, "Stop")):
        assert d["hook_event_name"] == event and d["session_id"] == SESSION
        assert d["cwd"].endswith("/billing-api") and d["transcript_path"].endswith(".jsonl")
        assert d["turn_id"]
    assert prompt["prompt"] == "PROMPT TEXT"
    assert stop["last_assistant_message"] == "REPLY TEXT" and stop["stop_hook_active"] is False


# ---- the served scripts -----------------------------------------------------------------------


def test_the_codex_scripts_are_served_without_sign_in_and_hold_no_token(anonymous, token):
    hook = anonymous.get("/api/time/codex-hook.sh")
    imp = anonymous.get("/api/time/codex-import.py")
    assert hook.status_code == 200 and imp.status_code == 200
    assert hook.text.startswith("#!/bin/bash") and imp.text.startswith("#!/usr/bin/env python3")
    assert "http://localhost:8000/api/activity" in hook.text and "exit 0" in hook.text
    assert "http://localhost:8000/api/activity/batch" in imp.text
    for text in (hook.text, imp.text):
        assert token not in text and "ldg_" not in text
    compile(imp.text, "ledger-import.py", "exec")
    compile(hook.text.split("2>&1 &\n", 1)[1].split("\nPY\n")[0], "the hook's Python", "exec")


@needs_bash
@pytest.mark.parametrize(
    ("fixture", "stdout"), [("hook-user-prompt-submit.json", ""), ("hook-stop.json", "{}\n")]
)
def test_the_hook_prints_json_only_on_stop_and_always_exits_0(anonymous, tmp_path, fixture, stdout):
    hook = tmp_path / "ledger-hook.sh"
    hook.write_text(anonymous.get("/api/time/codex-hook.sh").text)
    hook.chmod(0o755)
    r = subprocess.run(
        ["bash", str(hook)],
        input=(FIXTURES / fixture).read_text(),
        capture_output=True,
        text=True,
        timeout=30,
        env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin:/usr/local/bin"},
    )
    assert r.returncode == 0 and r.stdout == stdout, "Ledger unreachable and no token: still fine"


# ---- the importer -----------------------------------------------------------------------------


def test_the_importer_reads_turns_from_a_real_session_log(anonymous, tmp_path):
    imp = _importer(anonymous)
    log = tmp_path / "rollout.jsonl"
    log.write_text((FIXTURES / "rollout-two-turns.jsonl").read_text())
    evs, skipped, turns = imp["events"](str(log), "")
    assert (skipped, turns) == (0, 4)
    ctx = {"dir": "billing-api", "branch": "feature/ACME-42-retries", "session_id": SESSION}
    assert evs == [
        {**ctx, "event": "prompt", "at": "2026-12-11T03:56:58.901Z"},
        {**ctx, "event": "stop", "at": "2026-12-11T03:56:59.651Z"},
        {**ctx, "event": "prompt", "at": "2026-12-11T03:59:45.786Z"},
        {**ctx, "event": "stop", "at": "2026-12-11T03:59:46.470Z"},
    ]
    assert not any(t in json.dumps(evs) for t in TEXT), "never anything said"
    assert imp["events"](str(log), "2026-12-11T03:59")[0] == evs[2:], "--since"

    failed = tmp_path / "failed.jsonl"
    failed.write_text((FIXTURES / "rollout-failed-turn.jsonl").read_text())
    evs, skipped, turns = imp["events"](str(failed), "")
    assert [e["event"] for e in evs] == ["prompt", "stop"] and (skipped, turns) == (0, 2)


def test_unknown_and_changed_lines_are_skipped_and_counted(anonymous, tmp_path):
    imp = _importer(anonymous)
    real = (FIXTURES / "rollout-two-turns.jsonl").read_text().splitlines()
    turn = {"timestamp": "2026-12-11T04:10:00.000Z", "type": "event_msg"}
    lines = [
        json.dumps({**turn, "payload": {"type": "task_started"}}),  # before session_meta
        real[0],
        "not json at all",
        "[1, 2, 3]",
        json.dumps({"timestamp": "2026-12-11T04:00:00Z", "type": "event_msg"}),  # no payload
        json.dumps({"timestamp": "2026-12-11T04:00:00Z", "payload": {"type": "task_started"}}),
        json.dumps({"type": "event_msg", "payload": {"type": "task_complete"}}),  # no time
        json.dumps({**turn, "type": "brand_new_line_type", "payload": {"x": 1}}),  # ignored
        json.dumps({**turn, "payload": {"type": "turn_started_v2"}}),  # ignored
        "",
        *real[1:],
        json.dumps({**turn, "type": "session_meta", "payload": {"cwd": "/x"}}),  # no id
        json.dumps({**turn, "type": "session_meta", "payload": {"id": "someone-else"}}),
        json.dumps({**turn, "payload": {"type": "task_started"}}),
    ]
    log = tmp_path / "rollout.jsonl"
    log.write_text("\n".join(lines) + "\n")
    evs, skipped, turns = imp["events"](str(log), "")
    assert skipped == 7 and turns == 7
    assert [e["event"] for e in evs] == ["prompt", "stop", "prompt", "stop", "prompt"]
    assert {e["session_id"] for e in evs} == {SESSION}, "a later session_meta doesn't take over"

    renamed = tmp_path / "renamed.jsonl"
    renamed.write_text(
        (FIXTURES / "rollout-two-turns.jsonl")
        .read_text()
        .replace('"task_started"', '"turn_began"')
        .replace('"task_complete"', '"turn_ended"')
    )
    assert imp["events"](str(renamed), "") == ([], 0, 0), "a format change finds no turns"


def test_running_the_importer_twice_changes_nothing(
    anonymous, tmp_path, token, monkeypatch, via_board
):
    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics", dirs=["billing-api"])
    home = _codex_home(
        tmp_path,
        {
            f"rollout-2026-12-11T03-56-58-{SESSION}.jsonl": _recent("rollout-two-turns.jsonl"),
            "rollout-2026-12-11T03-56-15-x.jsonl": _recent("rollout-failed-turn.jsonl"),
            "rollout-2026-12-11T05-00-00-y.jsonl": '{"timestamp": "x", "type": "new"}\nnope\n',
        },
    )
    (home / "ledger-token").write_text(token + "\n")  # Codex's own token file
    (tmp_path / ".ledger-token").write_text("ldg_claude_codes_token_not_this_one\n")
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("LEDGER_TOKEN_FILE", raising=False)
    monkeypatch.setattr("sys.argv", ["ledger-import.py"])
    imp = _importer(anonymous)

    out = io.StringIO()
    monkeypatch.setattr("sys.stdout", out)
    err = io.StringIO()
    monkeypatch.setattr("sys.stderr", err)
    imp["main"]()
    assert "3 session logs, 6 events: 6 added, 0 already there" in out.getvalue()
    assert "2 unrecognised lines skipped" in out.getvalue()
    assert "no turns found in" in err.getvalue() and "05-00-00-y" in err.getvalue()
    assert not any(t in "".join(via_board) for t in TEXT), "never anything said"
    assert token not in out.getvalue() + err.getvalue()

    with session() as db:
        rows = db.scalars(select(ActivityEvent).where(ActivityEvent.session_id == SESSION)).all()
        assert len(rows) == 4
        assert {(r.tracker_id, r.source, r.dir) for r in rows} == {
            ("ACME-42", "import", "billing-api")
        }
        assert all(r.project_id for r in rows)
        total = len(db.scalars(select(ActivityEvent)).all())

    out.truncate(0)
    out.seek(0)
    imp["main"]()
    assert "6 events: 0 added, 6 already there" in out.getvalue()
    with session() as db:
        assert len(db.scalars(select(ActivityEvent)).all()) == total
