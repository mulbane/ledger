"""Ticket ids named in prompts: the hooks and importers find them on the person's machine and send
only the ids (at most three, in capitals as written), never the prompt's text."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from ledger.sources import claude_code, codex

FIXTURES = Path(__file__).parent / "fixtures" / "codex"
PROMPT = "Pick up ACME-57, then acme-61; keep UTF-8 and the ISO-9001 notes"
FOUND = ["ACME-57", "UTF-8", "ISO-9001"]
KEYS = {"dir", "branch", "session_id", "event"}
needs_bash = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


def _script(anonymous, path: str) -> dict:
    """A served importer, loaded as a module."""
    ns: dict = {"__name__": "ledger_import"}
    exec(compile(anonymous.get(path).text, "ledger-import.py", "exec"), ns)
    return ns


# ---- the rule ---------------------------------------------------------------------------------


@pytest.mark.parametrize("path", ["/api/time/import.py", "/api/time/codex-import.py"])
def test_only_ids_written_in_capitals_count_three_at_most(anonymous, path):
    find = _script(anonymous, path)["tickets_in"]
    assert find(PROMPT) == FOUND
    assert find("ACME-042 and ACME-42 again, GLOBEX-7") == ["ACME-42", "GLOBEX-7"], "once each"
    assert find("ACME-1 ACME-2 ACME-3 ACME-4") == ["ACME-1", "ACME-2", "ACME-3"]
    assert find("ACME-9", ["ACME-1", "ACME-2", "ACME-3"]) == ["ACME-1", "ACME-2", "ACME-3"]
    assert find("ACME-9 ACME-1", ["ACME-1"]) == ["ACME-1", "ACME-9"]
    assert find("re-1, covid-19, Acme-5, xACME-5, ACME-1234567, 42-7, A-1") == []
    assert find("(ACME-5) and billing/GLOBEX-12.") == ["ACME-5", "GLOBEX-12"]
    assert find(None) == [] and find("") == []


# ---- the hooks --------------------------------------------------------------------------------


@pytest.fixture
def catch(s, monkeypatch):
    """A stand-in board for the live hooks: what each one posts."""
    got: list = []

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
    yield got
    server.shutdown()


def _fire(script: str, tmp_path, body: dict, got: list, want: int):
    hook = tmp_path / "hook.sh"
    hook.write_text(script)
    hook.chmod(0o755)
    (tmp_path / "token").write_text("t")
    env = {"PATH": os.environ["PATH"], "LEDGER_TOKEN_FILE": str(tmp_path / "token")}
    env["HOME"] = str(tmp_path)
    body = {"cwd": str(tmp_path), "session_id": "s1", "transcript_path": "", **body}
    before = len(got)
    subprocess.run(["bash", str(hook)], input=json.dumps(body), text=True, env=env, timeout=10)
    deadline = time.time() + 8
    while len(got) < before + want and time.time() < deadline:
        time.sleep(0.1)
    time.sleep(0.5 if want else 2)  # the hook posts in the background
    return got[before:]


@needs_bash
@pytest.mark.parametrize("source", [claude_code, codex], ids=["claude", "codex"])
def test_a_hook_sends_the_ids_a_prompt_names_and_never_its_text(source, tmp_path, catch):
    hook = source.hook_script()
    [prompt] = _fire(
        hook, tmp_path, {"hook_event_name": "UserPromptSubmit", "prompt": PROMPT}, catch, 1
    )
    assert prompt["tickets"] == FOUND
    assert set(prompt) == KEYS | {"tickets"}, "only the ids, never the text"
    assert "acme-61" not in json.dumps(prompt) and "Pick up" not in json.dumps(prompt)

    many = {"hook_event_name": "UserPromptSubmit", "prompt": "ACME-1 ACME-2 ACME-3 ACME-4 ACME-5"}
    assert _fire(hook, tmp_path, many, catch, 1)[0]["tickets"] == ["ACME-1", "ACME-2", "ACME-3"]

    plain = {"hook_event_name": "UserPromptSubmit", "prompt": "tidy up the retry loop"}
    assert set(_fire(hook, tmp_path, plain, catch, 1)[0]) == KEYS, "no ids: no field"

    stop = {"hook_event_name": "Stop", "prompt": PROMPT, "last_assistant_message": "ACME-57"}
    [sent] = _fire(hook, tmp_path, stop, catch, 1)
    assert sent["event"] == "Stop" and set(sent) == KEYS, "a finished reply carries no ids"


@needs_bash
def test_the_claude_hook_sends_nothing_for_an_automated_prompt(tmp_path, catch):
    auto = {
        "hook_event_name": "UserPromptSubmit",
        "prompt": "<task-notification>ACME-57 finished</task-notification>",
    }
    assert _fire(claude_code.hook_script(), tmp_path, auto, catch, 0) == []


# ---- the Claude Code importer -----------------------------------------------------------------


def _line(kind, at, content=None, **more):
    d = {"type": kind, "timestamp": at, "cwd": "/home/dev/billing-api", "sessionId": "s1"}
    d["gitBranch"] = "feature/ACME-42-retries"
    if content is not None:
        d["message"] = {"content": content}
    if kind == "assistant":
        d["message"] = {"stop_reason": "end_turn", "content": [{"type": "text", "text": "ACME-99"}]}
    return json.dumps({**d, **more})


def test_the_claude_importer_sends_the_ids_each_prompt_names(anonymous, tmp_path):
    imp = _script(anonymous, "/api/time/import.py")
    t = tmp_path / "s1.jsonl"
    t.write_text(
        "\n".join(
            [
                _line("user", "2026-12-11T10:00:00Z", PROMPT),
                _line("assistant", "2026-12-11T10:01:00Z"),
                _line(
                    "user",
                    "2026-12-11T10:05:00Z",
                    [
                        {"type": "text", "text": "<ide_opened_file>GLOBEX-3.md</ide_opened_file>"},
                        {"type": "text", "text": "ACME-1 ACME-2 ACME-3 ACME-4"},
                    ],
                ),
                _line("assistant", "2026-12-11T10:06:00Z"),
                _line(
                    "user", "2026-12-11T10:10:00Z", "<task-notification>ACME-7</task-notification>"
                ),
                _line("assistant", "2026-12-11T10:11:00Z"),
                _line("user", "2026-12-11T10:20:00Z", "now the docs"),
                _line("assistant", "2026-12-11T10:21:00Z"),
            ]
        )
        + "\n"
    )
    evs = imp["events"](str(t), "")
    ctx = {"dir": "billing-api", "branch": "feature/ACME-42-retries", "session_id": "s1"}
    assert evs == [
        {**ctx, "event": "prompt", "at": "2026-12-11T10:00:00Z", "tickets": FOUND},
        {**ctx, "event": "stop", "at": "2026-12-11T10:01:00Z"},
        {
            **ctx,
            "event": "prompt",
            "at": "2026-12-11T10:05:00Z",
            "tickets": ["ACME-1", "ACME-2", "ACME-3"],
        },
        {**ctx, "event": "stop", "at": "2026-12-11T10:06:00Z"},
        {**ctx, "event": "prompt", "at": "2026-12-11T10:20:00Z"},
        {**ctx, "event": "stop", "at": "2026-12-11T10:21:00Z"},
    ], "an automated prompt sends nothing; added context isn't read; replies carry no ids"
    assert "Pick up" not in json.dumps(evs) and "acme-61" not in json.dumps(evs)


# ---- the Codex importer -----------------------------------------------------------------------


def _codex_log(tmp_path) -> Path:
    real = (FIXTURES / "rollout-two-turns.jsonl").read_text().splitlines()
    meta = real[0]

    def ev(at, payload, kind="event_msg"):
        return json.dumps({"timestamp": f"2026-12-11T{at}Z", "type": kind, "payload": payload})

    def item(text):
        return {
            "type": "message",
            "role": "user",
            "content": [{"type": "input_text", "text": text}],
        }

    lines = [
        meta,
        # a turn whose message is logged as an event after its start
        ev("10:00:00.000", {"type": "task_started"}),
        ev(
            "10:00:00.100",
            item("<environment_context>GLOBEX-3</environment_context>"),
            "response_item",
        ),
        ev("10:00:00.200", item(PROMPT), "response_item"),
        ev("10:00:00.300", {"type": "user_message", "message": PROMPT}),
        ev("10:00:05.000", {"type": "task_complete", "last_agent_message": "ACME-99"}),
        # a message logged before its turn's start, naming more than three
        ev("10:10:00.000", {"type": "user_message", "message": "ACME-1 ACME-2 ACME-3 ACME-4"}),
        ev("10:10:00.100", {"type": "task_started"}),
        ev("10:10:05.000", {"type": "task_complete"}),
        # a turn that names nothing
        ev("10:20:00.000", {"type": "task_started"}),
        ev("10:20:00.100", {"type": "user_message", "message": "now the docs"}),
        ev("10:20:05.000", {"type": "task_complete"}),
    ]
    log = tmp_path / "rollout.jsonl"
    log.write_text("\n".join(lines) + "\n")
    return log


def test_the_codex_importer_sends_the_ids_each_turns_message_names(anonymous, tmp_path):
    imp = _script(anonymous, "/api/time/codex-import.py")
    evs, skipped, turns = imp["events"](str(_codex_log(tmp_path)), "")
    assert (skipped, turns) == (0, 6)
    ctx = {"dir": "billing-api", "branch": "feature/ACME-42-retries"}
    ctx["session_id"] = "00000003-0000-4000-8000-000000000003"
    assert evs == [
        {**ctx, "event": "prompt", "at": "2026-12-11T10:00:00.000Z", "tickets": FOUND},
        {**ctx, "event": "stop", "at": "2026-12-11T10:00:05.000Z"},
        {
            **ctx,
            "event": "prompt",
            "at": "2026-12-11T10:10:00.100Z",
            "tickets": ["ACME-1", "ACME-2", "ACME-3"],
        },
        {**ctx, "event": "stop", "at": "2026-12-11T10:10:05.000Z"},
        {**ctx, "event": "prompt", "at": "2026-12-11T10:20:00.000Z"},
        {**ctx, "event": "stop", "at": "2026-12-11T10:20:05.000Z"},
    ]
    assert "Pick up" not in json.dumps(evs) and "GLOBEX-3" not in json.dumps(evs)


@pytest.mark.parametrize("source", ["claude", "codex"])
def test_what_an_importer_posts_holds_ids_and_never_text(anonymous, tmp_path, monkeypatch, source):
    if source == "claude":
        imp = _script(anonymous, "/api/time/import.py")
        log = tmp_path / "s1.jsonl"
        log.write_text(
            _line("user", "2026-12-11T10:00:00Z", PROMPT)
            + "\n"
            + _line("assistant", "2026-12-11T10:01:00Z")
            + "\n"
        )
    else:
        imp = _script(anonymous, "/api/time/codex-import.py")
        log = _codex_log(tmp_path)
    sent = []

    def urlopen(req, timeout=None):
        sent.append(json.loads(req.data))
        return io.BytesIO(b'{"added": 0, "skipped": 0}')

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    (tmp_path / "token").write_text("t")
    monkeypatch.setenv("LEDGER_TOKEN_FILE", str(tmp_path / "token"))
    monkeypatch.setattr("sys.argv", ["ledger-import.py", "--transcript", str(log)])
    monkeypatch.setattr("sys.stdout", io.StringIO())
    imp["main"]()
    events = [e for body in sent for e in body.get("events", [])]
    prompts = [e for e in events if e["event"] == "prompt"]
    assert prompts[0]["tickets"] == FOUND
    for e in events:
        extra = {"tickets"} if e["event"] == "prompt" and "tickets" in e else set()
        assert set(e) == KEYS | {"at"} | extra
    assert all("tickets" not in e for e in events if e["event"] == "stop")
    assert "Pick up" not in json.dumps(sent) and "acme-61" not in json.dumps(sent)
