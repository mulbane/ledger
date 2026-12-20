"""The sweep (#64): after a reply, the hook also re-imports other transcripts changed lately, so a
session whose last replies happened while Ledger was unreachable, and that then ended, gets in."""

from __future__ import annotations

import io
import json
import os
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from ledger import tokens
from ledger.db import session
from ledger.models import ActivityEvent, TokenUse


@pytest.fixture
def token():
    with session() as db:
        _, t = tokens.new(db, "sweep")
    return t


@pytest.fixture
def board(anonymous, monkeypatch):
    """Ledger, reached through urlopen; `board.down = True` makes it unreachable."""

    class Board:
        def __init__(self):
            self.down, self.sent = False, []

    b = Board()

    def urlopen(req, timeout=None):
        if b.down:
            raise urllib.error.URLError("connection refused")
        path = req.full_url.split("localhost:8000", 1)[1]
        b.sent.append(req.data.decode())
        r = anonymous.post(path, content=req.data, headers=dict(req.header_items()))
        assert r.status_code == 200, r.text
        return io.BytesIO(r.content)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return b


def _script(anonymous, path: str) -> dict:
    ns: dict = {"__name__": "ledger_import"}
    exec(compile(anonymous.get(path).text, "ledger-import.py", "exec"), ns)
    return ns


def _at(minutes_ago: float) -> str:
    t = datetime.now(UTC) - timedelta(minutes=minutes_ago)
    return t.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _prompt(sid, at):
    return json.dumps(
        {
            "type": "user",
            "timestamp": at,
            "sessionId": sid,
            "cwd": "/w/billing-api",
            "gitBranch": "feature/ACME-42-retries",
            "message": {"role": "user", "content": "SECRET-PROMPT"},
        }
    )


def _reply(sid, mid, at, stop="end_turn", out=100):
    return json.dumps(
        {
            "type": "assistant",
            "timestamp": at,
            "sessionId": sid,
            "cwd": "/w/billing-api",
            "gitBranch": "feature/ACME-42-retries",
            "message": {
                "id": mid,
                "model": "claude-opus-5-5",
                "role": "assistant",
                "stop_reason": stop,
                "content": [{"type": "text", "text": "SECRET-REPLY"}],
                "usage": {"input_tokens": 3, "output_tokens": out},
            },
        }
    )


def _write(path, *lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n")
    return str(path)


def _events(sid):
    with session() as db:
        return [
            e.event
            for e in db.scalars(
                select(ActivityEvent)
                .where(ActivityEvent.session_id == sid)
                .order_by(ActivityEvent.at)
            )
        ]


def _keys():
    with session() as db:
        return set(db.scalars(select(TokenUse.key)))


@pytest.fixture
def claude(anonymous, tmp_path, token, monkeypatch):
    """Claude Code's config folder, and a way to run the importer as the hook does."""
    cfg = tmp_path / "claude"
    (cfg / "projects" / "w").mkdir(parents=True)
    (tmp_path / ".ledger-token").write_text(token)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cfg))
    monkeypatch.delenv("LEDGER_TOKEN_FILE", raising=False)
    imp = _script(anonymous, "/api/time/import.py")

    def run(*args):
        monkeypatch.setattr("sys.argv", ["ledger-import.py", *args])
        out = io.StringIO()
        monkeypatch.setattr("sys.stdout", out)
        monkeypatch.setattr("sys.stderr", io.StringIO())
        return imp["main"](), out.getvalue()

    run.cfg = cfg
    run.state = cfg / "ledger-sweep.json"
    return run


def _rewind(state, seconds):
    "Make the last sweep look `seconds` older."
    d = json.loads(state.read_text())
    state.write_text(json.dumps({k: v - seconds for k, v in d.items()}))


def test_a_session_that_ended_while_ledger_was_down_gets_in_with_the_next_reply(claude, board):
    w = claude.cfg / "projects" / "w"
    ended = _write(
        w / "ended.jsonl",
        _prompt("ended", _at(30)),
        _reply("ended", "msg_e1", _at(29)),
    )
    _write(w / "ended" / "subagents" / "agent-1.jsonl", _reply("ended", "msg_e2", _at(29.5)))
    # Its last reply: Ledger was down, so the live send and the hook's import both failed.
    board.down = True
    assert claude("--transcript", ended, "--recent")[0] == 1
    assert not claude.state.exists(), "no sweep while Ledger is down"
    assert _events("ended") == []

    # Ledger is back; the session has ended. A reply in another session brings it in.
    board.down = False
    current = _write(
        w / "current.jsonl", _prompt("current", _at(2)), _reply("current", "msg_c1", _at(1))
    )
    code, out = claude("--transcript", current, "--recent")
    assert code is None, out
    assert _events("ended") == ["prompt", "stop"]
    assert _events("current") == ["prompt", "stop"]
    assert {"claude:msg_e1", "claude:msg_e2", "claude:msg_c1"} <= _keys(), "subagents too"
    assert "SECRET" not in "".join(board.sent), "never anything said"
    state = json.loads(claude.state.read_text())
    assert state["done"] == state["tried"]


def test_the_sweep_runs_at_most_every_ten_minutes_and_only_over_what_changed(claude, board):
    w = claude.cfg / "projects" / "w"
    current = _write(
        w / "current.jsonl", _prompt("current", _at(2)), _reply("current", "m1", _at(1))
    )
    claude("--transcript", current, "--recent")

    late = _write(w / "late.jsonl", _prompt("late", _at(5)), _reply("late", "m2", _at(4)))
    claude("--transcript", current, "--recent")
    assert _events("late") == [], "a sweep ran less than 10 minutes ago"

    _rewind(claude.state, 601)
    assert claude("--transcript", current, "--recent")[1].startswith("2 transcripts"), (
        "this one and the one changed since the last sweep"
    )
    assert _events("late") == ["prompt", "stop"]

    # A file not written since the last sweep isn't read again; one older than two days never.
    old = time.time() - 3 * 86400
    os.utime(late, (old, old))
    _rewind(claude.state, 601)
    assert claude("--transcript", current, "--recent")[1].startswith("1 transcripts")


def test_a_session_found_mid_turn_waits_for_its_turn_to_finish(claude, board):
    w = claude.cfg / "projects" / "w"
    busy = w / "busy.jsonl"
    first = [_prompt("busy", _at(20)), _reply("busy", "b1", _at(19))]
    # The second turn is still going: its last reply is waiting on a tool (or a permission).
    going = [_prompt("busy", _at(10)), _reply("busy", "b2", _at(9), stop="tool_use", out=7)]
    _write(busy, *first, *going)
    claude("--recent")
    assert _events("busy") == ["prompt", "stop"], "the finished turn only: no early stop"
    assert "claude:b2" not in _keys(), "no count taken before it's final"

    _write(
        busy,
        *first,
        *going,
        _reply("busy", "b2", _at(8), stop="tool_use", out=300),
        _reply("busy", "b3", _at(7)),
    )
    _rewind(claude.state, 601)
    claude("--recent")
    assert _events("busy") == ["prompt", "stop", "prompt", "stop"]
    with session() as db:
        assert db.scalar(select(TokenUse.output).where(TokenUse.key == "claude:b2")) == 300


def test_without_recent_the_importer_reads_only_what_it_did_before(claude, board):
    w = claude.cfg / "projects" / "w"
    current = _write(
        w / "current.jsonl", _prompt("current", _at(2)), _reply("current", "m1", _at(1))
    )
    _write(w / "other.jsonl", _prompt("other", _at(5)), _reply("other", "m2", _at(4)))
    claude("--transcript", current)
    assert _events("other") == [] and not claude.state.exists()


def test_codex_sweeps_its_logs_too(anonymous, tmp_path, token, monkeypatch, board):
    home = tmp_path / "codex"
    day = home / "sessions" / "2026" / "12" / "11"

    def log(sid, start, end):
        lines = [
            {
                "timestamp": start,
                "type": "session_meta",
                "payload": {"id": sid, "cwd": "/w/billing-api", "git": {"branch": "main"}},
            },
            {"timestamp": start, "type": "event_msg", "payload": {"type": "task_started"}},
            {"timestamp": end, "type": "event_msg", "payload": {"type": "task_complete"}},
        ]
        return _write(day / f"rollout-{sid}.jsonl", *map(json.dumps, lines))

    ended, current = log("ended", _at(30), _at(29)), log("current", _at(2), _at(1))
    (home / "ledger-token").write_text(token)
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.delenv("LEDGER_TOKEN_FILE", raising=False)
    monkeypatch.setattr("sys.stdout", io.StringIO())
    monkeypatch.setattr("sys.stderr", io.StringIO())
    imp = _script(anonymous, "/api/time/codex-import.py")

    monkeypatch.setattr("sys.argv", ["ledger-import.py", "--transcript", current])
    imp["main"]()
    assert _events("ended") == [], "without --recent, only its own log"
    monkeypatch.setattr("sys.argv", ["ledger-import.py", "--transcript", current, "--recent"])
    assert imp["main"]() is None
    assert _events("ended") == ["prompt", "stop"]
    assert os.path.exists(ended) and (home / "ledger-sweep.json").exists()


def test_the_hooks_ask_for_the_sweep(anonymous):
    for path in ("/api/time/hook.sh", "/api/time/codex-hook.sh"):
        assert '--transcript "$tp" --recent' in anonymous.get(path).text
