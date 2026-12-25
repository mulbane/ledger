"""Setting up from the board: API tokens, adding projects, the Connect page and its scripts.

The scripts run for real (`sh`), against a temporary HOME, with a stand-in `claude` command.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tomllib

import pytest

from ledger import service, tokens
from ledger.db import session

TOKEN_RE = re.compile(r"ldg_[A-Za-z0-9_-]{20,}")
needs_sh = pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX sh")

FAKE_CLAUDE = """#!/bin/sh
# Stands in for the claude command: keeps MCP server names in a file, logs every call.
state="$HOME/.fake-claude-servers"
printf '%s\\n' "$*" >> "$HOME/.fake-claude-log"
case "$1 $2" in
  "mcp get") grep -qx "$3" "$state" 2>/dev/null ;;
  "mcp remove") grep -vx "$3" "$state" > "$state.new" 2>/dev/null; mv "$state.new" "$state" ;;
  "mcp add") echo ledger >> "$state"; echo "Added HTTP MCP server with headers: $*" ;;
esac
"""


# ---- tokens -------------------------------------------------------------------------------


def test_tokens_are_made_listed_and_revoked_on_the_board(board, stranger):
    assert stranger.post("/settings/tokens", data={"name": "laptop"}).status_code == 403
    evil = {"origin": "https://elsewhere.example"}
    assert board.post("/settings/tokens", data={"name": "x"}, headers=evil).status_code == 403
    with session() as db:
        assert tokens.listing(db) == [], "refused posts make nothing"

    r = board.post("/settings/tokens", data={"name": "laptop"})
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    token = TOKEN_RE.search(r.text).group(0)
    assert "copy it now" in r.text and tokens.valid(token)

    page = board.get("/settings").text
    assert "laptop" in page and token not in page, "shown once, never again"
    assert token[:10] in page
    with session() as db:
        (row,) = tokens.listing(db)
        tid = row.id

    assert stranger.post(f"/settings/tokens/{tid}/revoke").status_code == 403
    assert tokens.valid(token)
    r = board.post(f"/settings/tokens/{tid}/revoke", follow_redirects=False)
    assert r.status_code == 303 and "Revoked" in r.headers["location"]
    assert not tokens.valid(token)
    assert "revoked" in board.get("/settings").text
    r = board.post("/settings/tokens/999/revoke", follow_redirects=False)
    assert "No%20token" in r.headers["location"]


def test_token_pages_need_sign_in(anonymous):
    r = anonymous.post("/settings/tokens", data={"name": "x"}, follow_redirects=False)
    assert r.status_code == 302
    with session() as db:
        assert tokens.listing(db) == []


# ---- projects -----------------------------------------------------------------------------


def test_adding_a_project_on_the_board(board, stranger):
    form = {
        "name": "billing-api",
        "client": "Acme  Robotics",
        "dirs": "billing-api, billing-tools",
        "priority": "2",
    }
    assert stranger.post("/projects", data=form).status_code == 403
    r = board.post("/projects", data=form, follow_redirects=False)
    assert r.status_code == 303 and "Added%20billing-api" in r.headers["location"]
    assert "client=Acme%20Robotics" in r.headers["location"]
    with session() as db:
        p = service.find(db, "billing-api")
        assert p.client == "Acme Robotics" and p.dirs == ["billing-api", "billing-tools"]
        assert p.priority == 2 and p.status == "active"
    page = board.get("/projects?client=Acme Robotics&note=Added").text
    assert '<option value="Acme Robotics">' in page, "existing clients are suggested"
    assert "billing-api" in page and "Added" in page

    again = board.post("/projects", data=form, follow_redirects=False)
    assert "already%20a%20project" in again.headers["location"]
    bad = board.post("/projects", data={**form, "name": "x", "priority": "9"})
    assert "Priority is 1" in bad.text
    secret = {"name": "data-pipeline", "client": "acct 123456789012", "priority": "3"}
    r = board.post("/projects", data=secret, follow_redirects=False)
    assert "12-digit" in r.headers["location"], "the same text checks as `ledger add`"
    r = board.post("/projects", data={**secret, "client": "", "dirs": "AKIAABCDEFGHIJKLMNOP"})
    assert "nothing was saved" in r.text
    with session() as db:
        assert [p.name for p in service.projects(db)] == ["billing-api"]

    r = board.post("/projects", data={"name": "side-project"}, follow_redirects=False)
    assert r.status_code == 303 and "Added" in r.headers["location"]
    with session() as db:
        assert service.find(db, "side-project").client is None


# ---- the Connect page -----------------------------------------------------------------------


def test_the_connect_page_makes_a_token_and_one_command(board, stranger):
    r = board.get("/connect", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/settings#connect", "old links"
    page = board.get("/settings").text
    assert "Claude Code" in page and "Codex" in page and 'id="connect"' in page
    assert 'href="/connect"' not in page, "no Connect in the navigation"
    assert stranger.post("/connect", data={"tool": "codex"}).status_code == 403

    r = board.post("/connect", data={"tool": "claude-code", "name": ""})
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    token = TOKEN_RE.search(r.text).group(0)
    assert f"curl -fsS http://localhost:8000/connect/claude-code.sh | sh -s -- {token}" in r.text
    assert tokens.valid(token)
    r = board.post("/connect", data={"tool": "codex", "name": "Codex on the build box"})
    assert "/connect/codex.sh | sh -s -- ldg_" in r.text
    with session() as db:
        names = [t.name for t in tokens.listing(db)]
    assert names == ["Claude Code on this machine", "Codex on the build box"]


def test_the_scripts_are_served_without_sign_in_and_hold_no_token(anonymous):
    with session() as db:
        _, token = tokens.new(db, "laptop")
    for path in ("/connect/claude-code.sh", "/connect/codex.sh"):
        script = anonymous.get(path)
        assert script.status_code == 200, "fetched by curl, without signing in"
        assert script.text.startswith("#!/bin/sh") and "set -eu" in script.text
        assert "ldg_" not in script.text and token not in script.text
    assert "## Work ledger" in anonymous.get("/connect/CLAUDE.md.snippet").text
    assert "AGENTS" not in anonymous.get("/connect/CLAUDE.md.snippet").text
    assert anonymous.get("/connect/OTHER.md.snippet").status_code == 404
    assert anonymous.get("/connect", follow_redirects=False).status_code == 302


def test_session_notes_follow_the_states_and_blocker_details_allowed(anonymous, s, monkeypatch):
    from ledger import connect, mcpserver

    def notes():
        served = {n: anonymous.get(f"/connect/{n}.md.snippet").text for n in ("CLAUDE", "AGENTS")}
        scripts = (connect.claude_code_script(), connect.codex_script())
        return served, scripts, mcpserver.instructions()

    served, scripts, instructions = notes()
    for text in (*served.values(), instructions):
        flat = " ".join(text.split())
        assert ", ".join(s.task_states) in flat, "every state, in order"
        assert "`waiting_on`" in text and "`since`" in text
        assert "`unblocks_when`" not in text, "blocker prose is off by default"
    for text in served.values():
        assert "__" not in text, "every placeholder is filled in"
        assert all(len(line) <= 100 for line in text.splitlines()), "it wraps like the rest"
    assert served["CLAUDE"].rstrip() in scripts[0] and served["AGENTS"].rstrip() in scripts[1]

    monkeypatch.setattr(s, "task_states", ["queued", "on hold", "shipped"])
    monkeypatch.setattr(s, "free_text_allowed", [*s.free_text_allowed, "blockers"])
    served, _, instructions = notes()
    for text in (*served.values(), instructions):
        flat = " ".join(text.split())
        assert "queued, on hold, shipped" in flat and "in review" not in flat
        assert "`unblocks_when`" in text and "`meanwhile`" in text and "`ask`" in text


def test_first_run_setup_says_where_the_code_is(anonymous):
    page = anonymous.get("/setup").text
    assert "docker logs ledger" in page and "ledger serve" in page


# ---- the scripts, run ---------------------------------------------------------------------


def _bin(tmp_path, with_claude=True):
    """A PATH directory with python3 (this interpreter) and, optionally, a fake claude."""
    d = tmp_path / "bin"
    d.mkdir(exist_ok=True)
    py = d / "python3"
    py.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    py.chmod(0o755)
    if with_claude:
        c = d / "claude"
        c.write_text(FAKE_CLAUDE)
        c.chmod(0o755)
    elif (d / "claude").exists():
        (d / "claude").unlink()
    return d


def _run(script: str, token: str, home, bindir):
    env = {"HOME": str(home), "PATH": f"{bindir}{os.pathsep}/usr/bin{os.pathsep}/bin"}
    return subprocess.run(
        ["sh", "-s", "--", token],
        input=script,
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )


def _mode(path) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


@needs_sh
def test_the_claude_code_script_keeps_existing_hooks_and_is_safe_to_run_twice(board, tmp_path):
    home = tmp_path / "home"
    cfg = home / ".claude"
    cfg.mkdir(parents=True)
    before = {
        "model": "opus",
        "hooks": {
            "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "echo hi"}]}],
            "PreToolUse": [
                {"matcher": "Bash", "hooks": [{"type": "command", "command": "guard.sh"}]}
            ],
        },
    }
    (cfg / "settings.json").write_text(json.dumps(before, indent=2))
    script = board.get("/connect/claude-code.sh").text
    token = TOKEN_RE.search(board.post("/connect", data={"tool": "claude-code"}).text).group(0)
    bindir = _bin(tmp_path)

    first = _run(script, token, home, bindir)
    assert first.returncode == 0, first.stderr
    out = first.stdout + first.stderr
    assert token not in out, "the token is never echoed"
    assert "added ledger" in out and "added the Stop hook" in out
    assert "## Work ledger" in out, "the CLAUDE.md snippet is printed"

    after = json.loads((cfg / "settings.json").read_text())
    assert (
        after["model"] == "opus" and after["hooks"]["PreToolUse"] == before["hooks"]["PreToolUse"]
    )
    ups = after["hooks"]["UserPromptSubmit"]
    assert ups[0] == before["hooks"]["UserPromptSubmit"][0], "the existing hook is kept"
    hook = str(cfg / "hooks" / "ledger-hook.sh")
    assert ups[1] == {"hooks": [{"type": "command", "command": hook}]}
    assert after["hooks"]["Stop"] == [{"hooks": [{"type": "command", "command": hook}]}]

    assert (cfg / "hooks" / "ledger-hook.sh").read_text() == board.get("/api/time/hook.sh").text
    assert (cfg / "hooks" / "ledger-import.py").read_text() == board.get("/api/time/import.py").text
    assert _mode(cfg / "hooks" / "ledger-hook.sh") & 0o100
    assert (home / ".ledger-token").read_text().strip() == token
    assert _mode(home / ".ledger-token") == 0o600
    log = (home / ".fake-claude-log").read_text()
    assert "mcp add --transport http --scope user ledger http://localhost:8000/mcp" in log
    assert f"Authorization: Bearer {token}" in log

    settings_text = (cfg / "settings.json").read_text()
    second = _run(script, token, home, bindir)
    assert second.returncode == 0, second.stderr
    assert token not in second.stdout + second.stderr
    assert "replacing the existing user-scope server" in second.stdout
    assert "the Stop hook is already there" in second.stdout
    assert "unchanged: the token file" in second.stdout
    assert (cfg / "settings.json").read_text() == settings_text, "run twice: nothing doubled"
    assert (home / ".fake-claude-servers").read_text().split() == ["ledger"]
    assert not list(cfg.rglob("*.ledger-tmp")) and not list(home.glob("*.ledger-tmp"))


@needs_sh
def test_the_claude_code_script_stops_without_claude_or_a_token(anonymous, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    script = anonymous.get("/connect/claude-code.sh").text
    r = _run(script, "ldg_abcdefghijklmnopqrstuvwxyz", home, _bin(tmp_path, with_claude=False))
    assert r.returncode != 0 and "claude command" in r.stderr
    r = _run(script, "", home, _bin(tmp_path))
    assert r.returncode != 0 and "pass the token" in r.stderr
    r = _run(script, "ldg_x; rm -rf /", home, _bin(tmp_path))
    assert r.returncode != 0 and "doesn't look like a Ledger token" in r.stderr
    assert not (home / ".claude").exists() and not (home / ".ledger-token").exists()


@needs_sh
def test_the_claude_code_script_refuses_a_broken_settings_file(board, tmp_path):
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / "settings.json").write_text("{ not json")
    script = board.get("/connect/claude-code.sh").text
    r = _run(script, "ldg_abcdefghijklmnopqrstuvwxyz", home, _bin(tmp_path))
    assert r.returncode != 0 and "isn't valid JSON" in r.stderr
    assert (home / ".claude" / "settings.json").read_text() == "{ not json"


CODEX_CONFIG = """model = "o3"

[mcp_servers.other]
command = "other-server"
args = ["--flag"]

[mcp_servers.ledger]
url = "http://old.example/mcp"

[mcp_servers.ledger.env]
OLD = "1"

[profiles.fast]
model = "o4-mini"
"""


@needs_sh
def test_the_codex_script_keeps_other_entries_and_is_safe_to_run_twice(board, tmp_path):
    home = tmp_path / "home"
    (home / ".codex").mkdir(parents=True)
    config_toml = home / ".codex" / "config.toml"
    config_toml.write_text(CODEX_CONFIG)
    hooks_json = home / ".codex" / "hooks.json"
    hooks_before = {
        "hooks": {
            "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "notify.sh"}]}],
            "PreToolUse": [
                {"matcher": "Bash", "hooks": [{"type": "command", "command": "guard.sh"}]}
            ],
        }
    }
    hooks_json.write_text(json.dumps(hooks_before, indent=2))
    script = board.get("/connect/codex.sh").text
    token = TOKEN_RE.search(board.post("/connect", data={"tool": "codex"}).text).group(0)
    bindir = _bin(tmp_path)

    first = _run(script, token, home, bindir)
    assert first.returncode == 0, first.stderr
    out = first.stdout + first.stderr
    assert token not in out
    assert "replaced [mcp_servers.ledger]" in out
    assert "export LEDGER_TOKEN=" in out and "## Work ledger" in out
    trust = "Open Codex and type /hooks to trust Ledger's hooks; time tracking starts after that."
    assert trust in out
    assert "added the UserPromptSubmit hook" in out and "added the Stop hook" in out

    cfg = tomllib.loads(config_toml.read_text())
    assert cfg["model"] == "o3" and cfg["profiles"] == {"fast": {"model": "o4-mini"}}
    assert cfg["mcp_servers"]["other"] == {"command": "other-server", "args": ["--flag"]}
    assert cfg["mcp_servers"]["ledger"] == {
        "url": "http://localhost:8000/mcp",
        "bearer_token_env_var": "LEDGER_TOKEN",
    }
    assert (home / ".codex" / "ledger-token").read_text().strip() == token
    assert _mode(home / ".codex" / "ledger-token") == 0o600
    assert not (home / ".ledger-token").exists(), "Codex keeps its own token file"
    assert 'export LEDGER_TOKEN="$(cat ' + str(home / ".codex" / "ledger-token") in out

    hooks_dir = home / ".codex" / "hooks"
    assert (hooks_dir / "ledger-hook.sh").read_text() == board.get("/api/time/codex-hook.sh").text
    served_importer = board.get("/api/time/codex-import.py").text
    assert (hooks_dir / "ledger-import.py").read_text() == served_importer
    assert _mode(hooks_dir / "ledger-hook.sh") & 0o100
    hooks = json.loads(hooks_json.read_text())["hooks"]
    command = str(hooks_dir / "ledger-hook.sh")
    ours = {"hooks": [{"type": "command", "command": command, "timeout": 30}]}
    assert hooks["PreToolUse"] == hooks_before["hooks"]["PreToolUse"]
    assert hooks["UserPromptSubmit"] == [hooks_before["hooks"]["UserPromptSubmit"][0], ours]
    assert hooks["Stop"] == [ours]

    text = config_toml.read_text()
    hooks_text = hooks_json.read_text()
    second = _run(script, token, home, bindir)
    assert second.returncode == 0, second.stderr
    assert token not in second.stdout + second.stderr
    assert "unchanged: [mcp_servers.ledger]" in second.stdout
    assert "the Stop hook is already there" in second.stdout
    assert config_toml.read_text() == text
    assert hooks_json.read_text() == hooks_text, "run twice: nothing doubled"
    assert not list((home / ".codex").rglob("*.ledger-tmp"))

    fresh = tmp_path / "fresh"
    fresh.mkdir()
    r = _run(script, token, fresh, bindir)
    assert r.returncode == 0, r.stderr
    assert "added [mcp_servers.ledger]" in r.stdout
    assert tomllib.loads((fresh / ".codex" / "config.toml").read_text())["mcp_servers"] == {
        "ledger": {"url": "http://localhost:8000/mcp", "bearer_token_env_var": "LEDGER_TOKEN"}
    }
    fresh_hooks = json.loads((fresh / ".codex" / "hooks.json").read_text())["hooks"]
    assert sorted(fresh_hooks) == ["Stop", "UserPromptSubmit"]


@needs_sh
def test_the_codex_script_leaves_a_broken_hooks_file_alone(anonymous, tmp_path):
    home = tmp_path / "home"
    (home / ".codex").mkdir(parents=True)
    (home / ".codex" / "hooks.json").write_text("{ not json")
    script = anonymous.get("/connect/codex.sh").text
    r = _run(script, "ldg_abcdefghijklmnopqrstuvwxyz", home, _bin(tmp_path))
    assert r.returncode != 0 and "isn't valid JSON" in r.stderr
    assert (home / ".codex" / "hooks.json").read_text() == "{ not json"


@needs_sh
def test_the_codex_script_leaves_a_broken_config_alone(anonymous, tmp_path):
    home = tmp_path / "home"
    (home / ".codex").mkdir(parents=True)
    (home / ".codex" / "config.toml").write_text("model = \n")
    script = anonymous.get("/connect/codex.sh").text
    r = _run(script, "ldg_abcdefghijklmnopqrstuvwxyz", home, _bin(tmp_path))
    assert r.returncode != 0 and "isn't valid TOML" in r.stderr
    assert (home / ".codex" / "config.toml").read_text() == "model = \n"
    assert not (home / ".ledger-token").exists()
    assert not (home / ".codex" / "ledger-token").exists()


@needs_sh
def test_claude_code_and_codex_on_one_machine_each_keep_their_own_token(board, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    bindir = _bin(tmp_path)

    def connect(tool):
        page = board.post("/connect", data={"tool": tool}).text
        return TOKEN_RE.search(page).group(0)

    claude_token, codex_token = connect("claude-code"), connect("codex")
    for tool, token in (("claude-code", claude_token), ("codex", codex_token)):
        r = _run(board.get(f"/connect/{tool}.sh").text, token, home, bindir)
        assert r.returncode == 0, r.stderr
    claude_file, codex_file = home / ".ledger-token", home / ".codex" / "ledger-token"
    assert claude_file.read_text().strip() == claude_token, "Codex's Connect left it alone"
    assert codex_file.read_text().strip() == codex_token
    assert _mode(claude_file) == 0o600 and _mode(codex_file) == 0o600

    # Connecting Claude Code again, afterwards, doesn't touch Codex's file either.
    r = _run(board.get("/connect/claude-code.sh").text, claude_token, home, bindir)
    assert r.returncode == 0, r.stderr
    assert codex_file.read_text().strip() == codex_token

    # And each tool's scripts read their own file.
    env = {"HOME": str(home), "PATH": f"{bindir}{os.pathsep}/usr/bin{os.pathsep}/bin"}
    for script, token in (
        (home / ".claude" / "hooks" / "ledger-import.py", claude_token),
        (home / ".codex" / "hooks" / "ledger-import.py", codex_token),
    ):
        code = (
            f"exec(open({str(script)!r}).read().split('def folder', 1)[0]); print(ledger_token())"
        )
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env)
        assert r.returncode == 0, r.stderr
        assert r.stdout.strip() == token
