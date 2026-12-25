"""Settings → Connect: the setup scripts: one command sets up Claude Code or Codex on a machine.

The board serves `GET /connect/claude-code.sh` and `GET /connect/codex.sh`, generated from the
settings. They hold no token: it's passed as the script's argument
(`curl -fsS <board_url>/connect/claude-code.sh | sh -s -- <token>`) and written only to the token
file. Both are POSIX sh with `set -eu`, change nothing they don't print, and are safe to run again.
Everything they do is wrapped in a function that's called on the last line, so a download cut
short runs nothing.
"""

from __future__ import annotations

import textwrap
from importlib.resources import files

from .config import settings
from .sources import claude_code, codex

TOOLS = {"claude-code": "Claude Code", "codex": "Codex"}


BLOCKER_DETAIL = (
    "Also `unblocks_when` (exactly what unblocks it), `meanwhile` (what's happening meanwhile) and"
    " `ask` (what to ask for at standup, if anything)."
)


def snippet(name: str) -> str:
    """`CLAUDE.md` or `AGENTS.md`: the instructions that tell sessions to use Ledger, filled in
    from the settings: this instance's ticket states, and the blocker details it keeps."""
    s = settings()
    text = (files("ledger") / "snippets" / f"{name}.snippet").read_text()
    detail = f" {BLOCKER_DETAIL}" if s.free_text("blockers") else ""
    return _wrap(
        text.replace("__STATES__", ", ".join(s.task_states)).replace("__BLOCKER_DETAIL__", detail)
    )


def _wrap(text: str, width: int = 100) -> str:
    """Rewrap each bullet (a "- " line and the indented lines under it) to `width`, so a list
    filled in from the settings reads like the rest."""
    blocks: list[list[str]] = []
    for line in text.split("\n"):
        if line.startswith("  ") and blocks and blocks[-1][0].startswith("- "):
            blocks[-1].append(line)
        else:
            blocks.append([line])
    lines: list[str] = []
    for b in blocks:
        if not b[0].startswith("- "):
            lines += b
            continue
        lines += textwrap.wrap(
            " ".join(x.strip() for x in b)[2:],
            width,
            initial_indent="- ",
            subsequent_indent="  ",
            break_on_hyphens=False,
            break_long_words=False,
        )
    return "\n".join(lines)


def _sq(text: str) -> str:
    """A shell single-quoted string."""
    return "'" + text.replace("'", "'\\''") + "'"


def _heredoc(path_var: str, body: str, tag: str) -> str:
    """Shell that writes `body` to a temporary file next to `$path_var`."""
    assert f"\n{tag}\n" not in f"\n{body}\n"
    return f"cat > \"${path_var}.ledger-tmp\" <<'{tag}'\n{body.rstrip(chr(10))}\n{tag}\n"


_COMMON = r"""#!/bin/sh
# __TITLE__
# From __URL__/connect. Holds no token: pass it as the argument.
#   curl -fsS __URL__/connect/__NAME__.sh | sh -s -- <token>
# Prints every change it makes, and is safe to run again.
set -eu

URL=__URL_Q__
TOKEN_FILE_SETTING=__TOKEN_FILE_Q__

say() { printf '%s\n' "$*"; }
fail() { printf 'ledger: %s\n' "$*" >&2; exit 1; }

check_token() {
  case "$TOKEN" in
    '') fail "pass the token from Settings > Connect on the board: ... | sh -s -- <token>" ;;
    *[!A-Za-z0-9_.-]*) fail "that doesn't look like a Ledger token; copy the command again from Settings > Connect" ;;
  esac
}

expand_path() {
  case "$1" in
    "~") printf '%s\n' "$HOME" ;;
    "~/"*) printf '%s/%s\n' "$HOME" "${1#\~/}" ;;
    *) printf '%s\n' "$1" ;;
  esac
}

# put_file TARGET MODE: move TARGET.ledger-tmp into place unless TARGET already says the same.
put_file() {
  if [ -f "$1" ] && cmp -s "$1.ledger-tmp" "$1"; then
    rm -f "$1.ledger-tmp"
    chmod "$2" "$1"
    say "  unchanged: $1"
  else
    if [ -f "$1" ]; then what="updated"; else what="installed"; fi
    chmod "$2" "$1.ledger-tmp"
    mv "$1.ledger-tmp" "$1"
    say "  $what: $1"
  fi
}

# write_token FILE: the token, readable only by you (mode 600). Never printed.
write_token() {
  mkdir -p "$(dirname "$1")"
  old_umask=$(umask)
  umask 077
  printf '%s\n' "$TOKEN" > "$1.ledger-tmp"
  umask "$old_umask"
  if [ -f "$1" ] && cmp -s "$1.ledger-tmp" "$1"; then
    rm -f "$1.ledger-tmp"
    chmod 600 "$1"
    say "  unchanged: the token file $1 (mode 600)"
  else
    chmod 600 "$1.ledger-tmp"
    mv "$1.ledger-tmp" "$1"
    say "  wrote the token to $1 (mode 600)"
  fi
}
"""

_CLAUDE_CODE = r"""
main() {
  TOKEN="${1:-}"
  check_token
  command -v claude >/dev/null 2>&1 || fail "the claude command isn't on your PATH; install Claude Code first, then run this again"
  command -v python3 >/dev/null 2>&1 || fail "python3 is needed (the time hook and the settings merge use it); install it, then run this again"
  CFG="${CLAUDE_CONFIG_DIR:-$HOME/.claude}"
  HOOKS="$CFG/hooks"
  if [ -n "${LEDGER_TOKEN_FILE:-}" ]; then TOKEN_FILE=$(expand_path "$LEDGER_TOKEN_FILE")
  elif [ -n "$TOKEN_FILE_SETTING" ]; then TOKEN_FILE=$(expand_path "$TOKEN_FILE_SETTING")
  elif [ -n "${CLAUDE_CONFIG_DIR:-}" ]; then TOKEN_FILE="$CLAUDE_CONFIG_DIR/ledger-token"
  else TOKEN_FILE="$HOME/.ledger-token"
  fi

  say "Connecting Claude Code to Ledger at $URL"

  say "MCP server:"
  if claude mcp get ledger >/dev/null 2>&1 </dev/null; then
    if claude mcp remove ledger --scope user >/dev/null 2>&1 </dev/null; then
      say "  replacing the existing user-scope server named ledger"
    else
      say "  a server named ledger is registered in another scope (project or local); left it alone"
    fi
  fi
  if out=$(claude mcp add --transport http --scope user ledger "$URL/mcp" --header "Authorization: Bearer $TOKEN" 2>&1 </dev/null); then
    say "  added ledger ($URL/mcp, user scope)"
  else
    printf '%s\n' "$out" | sed "s/$TOKEN/<token>/g" >&2
    fail "claude mcp add didn't work (above)"
  fi

  say "Time hook and importer:"
  mkdir -p "$HOOKS"
  __WRITE_HOOK__
  put_file "$HOOKS/ledger-hook.sh" 755
  __WRITE_IMPORT__
  put_file "$HOOKS/ledger-import.py" 755

  say "Token:"
  write_token "$TOKEN_FILE"

  say "Hooks in $CFG/settings.json:"
  python3 - "$CFG/settings.json" "$HOOKS/ledger-hook.sh" <<'LEDGER_PY'
import json, os, shlex, sys

path, hook = sys.argv[1], sys.argv[2]
command = shlex.quote(hook)
try:
    with open(path) as f:
        text = f.read()
except FileNotFoundError:
    text = ""
try:
    data = json.loads(text) if text.strip() else {}
except ValueError as e:
    sys.exit(f"ledger: {path} isn't valid JSON ({e}); left it as it is. Fix it and run this again.")
hooks = data.setdefault("hooks", {}) if isinstance(data, dict) else None
if not isinstance(hooks, dict):
    sys.exit(f"ledger: {path} has an unexpected shape; left it as it is. Add the hooks by hand.")
changed = []
for event in ("UserPromptSubmit", "Stop"):
    groups = hooks.setdefault(event, [])
    if not isinstance(groups, list):
        sys.exit(f"ledger: hooks.{event} in {path} isn't a list; left it as it is.")
    present = any(
        "ledger-hook.sh" in str(h.get("command", ""))
        for g in groups if isinstance(g, dict)
        for h in g.get("hooks") or [] if isinstance(h, dict)
    )
    if present:
        print(f"  unchanged: the {event} hook is already there")
    else:
        groups.append({"hooks": [{"type": "command", "command": command}]})
        changed.append(event)
        print(f"  added the {event} hook")
if changed:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".ledger-tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
        f.write("\n")
    if os.path.exists(path):
        os.chmod(tmp, os.stat(path).st_mode & 0o777)
    os.replace(tmp, path)
    print(f"  saved {path} (every other setting and hook kept)")
LEDGER_PY

  say ""
  say "Done. Start a new Claude Code session to use Ledger."
  say "To import past sessions once: python3 $HOOKS/ledger-import.py --since YYYY-MM-DD"
  say ""
  say "Last step, by hand: add this to your project's CLAUDE.md (also at $URL/connect/CLAUDE.md.snippet):"
  say ""
  cat <<'LEDGER_SNIPPET'
__SNIPPET__
LEDGER_SNIPPET
}

main "$@"
"""

_CODEX = r"""
main() {
  TOKEN="${1:-}"
  check_token
  command -v python3 >/dev/null 2>&1 || fail "python3 (3.11 or later) is needed to edit Codex's config.toml and hooks.json, and for the time hook; install it, then run this again"
  python3 -c 'import tomllib' >/dev/null 2>&1 || fail "python3 is too old to read TOML (3.11 or later is needed); nothing was changed"
  command -v codex >/dev/null 2>&1 || say "Note: the codex command isn't on your PATH; setting it up anyway."
  CODEX_DIR="${CODEX_HOME:-$HOME/.codex}"
  HOOKS="$CODEX_DIR/hooks"
  # Codex keeps its own token file, so connecting Claude Code on the same machine (or revoking
  # either token) never touches the other tool's.
  if [ -n "${LEDGER_TOKEN_FILE:-}" ]; then TOKEN_FILE=$(expand_path "$LEDGER_TOKEN_FILE")
  else TOKEN_FILE="$CODEX_DIR/ledger-token"
  fi

  say "Connecting Codex to Ledger at $URL"

  say "MCP server in $CODEX_DIR/config.toml:"
  python3 - "$CODEX_DIR/config.toml" "$URL/mcp" <<'LEDGER_PY'
import json, os, re, sys, tomllib

path, url = sys.argv[1], sys.argv[2]
try:
    with open(path) as f:
        old = f.read()
except FileNotFoundError:
    old = ""
try:
    tomllib.loads(old)
except tomllib.TOMLDecodeError as e:
    sys.exit(f"ledger: {path} isn't valid TOML ({e}); left it as it is. Fix it and run this again.")
any_header = re.compile(r'^\s*\[\[?\s*[A-Za-z0-9_."\x27 -]+\s*\]\]?\s*(#.*)?$')
ours = re.compile(r'^\s*\[\s*mcp_servers\s*\.\s*("ledger"|ledger)\s*(\.[^\]]*)?\]\s*(#.*)?$')
kept, skipping, existed = [], False, False
for line in old.splitlines(keepends=True):
    if any_header.match(line):
        skipping = bool(ours.match(line))
        existed = existed or skipping
    if not skipping:
        kept.append(line)
rest = "".join(kept).rstrip("\n")
try:
    servers = tomllib.loads(rest).get("mcp_servers", {})
except tomllib.TOMLDecodeError:
    servers = {"ledger": None}
if "ledger" in servers:
    sys.exit(f"ledger: {path} defines mcp_servers.ledger in a form this script can't edit; "
             "nothing was changed. Remove it by hand and run this again.")
block = (f"[mcp_servers.ledger]\nurl = {json.dumps(url)}\n"
         'bearer_token_env_var = "LEDGER_TOKEN"\n')
new = (rest + "\n\n" if rest else "") + block
tomllib.loads(new)
if new == old:
    print("  unchanged: [mcp_servers.ledger] is already set")
else:
    print(f"  {'replaced' if existed else 'added'} [mcp_servers.ledger] (every other entry kept)")
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".ledger-tmp"
    with open(tmp, "w") as f:
        f.write(new)
    if os.path.exists(path):
        os.chmod(tmp, os.stat(path).st_mode & 0o777)
    os.replace(tmp, path)
    print(f"  saved {path}")
LEDGER_PY

  say "Time hook and importer:"
  mkdir -p "$HOOKS"
  __WRITE_HOOK__
  put_file "$HOOKS/ledger-hook.sh" 755
  __WRITE_IMPORT__
  put_file "$HOOKS/ledger-import.py" 755

  say "Token:"
  write_token "$TOKEN_FILE"

  say "Hooks in $CODEX_DIR/hooks.json:"
  python3 - "$CODEX_DIR/hooks.json" "$HOOKS/ledger-hook.sh" <<'LEDGER_PY'
import json, os, shlex, sys

path, hook = sys.argv[1], sys.argv[2]
command = shlex.quote(hook)
try:
    with open(path) as f:
        text = f.read()
except FileNotFoundError:
    text = ""
try:
    data = json.loads(text) if text.strip() else {}
except ValueError as e:
    sys.exit(f"ledger: {path} isn't valid JSON ({e}); left it as it is. Fix it and run this again.")
hooks = data.setdefault("hooks", {}) if isinstance(data, dict) else None
if not isinstance(hooks, dict):
    sys.exit(f"ledger: {path} has an unexpected shape; left it as it is. Add the hooks by hand.")
for event in ("UserPromptSubmit", "Stop"):
    if not isinstance(hooks.setdefault(event, []), list):
        sys.exit(f"ledger: hooks.{event} in {path} isn't a list; left it as it is.")
changed = []
for event in ("UserPromptSubmit", "Stop"):
    groups = hooks[event]
    present = any(
        "ledger-hook.sh" in str(h.get("command", ""))
        for g in groups if isinstance(g, dict)
        for h in g.get("hooks") or [] if isinstance(h, dict)
    )
    if present:
        print(f"  unchanged: the {event} hook is already there")
    else:
        groups.append({"hooks": [{"type": "command", "command": command, "timeout": 30}]})
        changed.append(event)
        print(f"  added the {event} hook")
if changed:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".ledger-tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
        f.write("\n")
    if os.path.exists(path):
        os.chmod(tmp, os.stat(path).st_mode & 0o777)
    os.replace(tmp, path)
    print(f"  saved {path} (every other hook kept)")
LEDGER_PY

  say ""
  say "Done. Codex reads the token from LEDGER_TOKEN: add this line to your shell's profile"
  say "(~/.zshrc or ~/.bashrc), then start Codex from a new shell:"
  say ""
  say "  export LEDGER_TOKEN=\"\$(cat $TOKEN_FILE)\""
  say ""
  say "One more step for time tracking: Open Codex and type /hooks to trust Ledger's hooks; time tracking starts after that."
  say "To import past sessions once: python3 $HOOKS/ledger-import.py --since YYYY-MM-DD"
  say ""
  say "Last step, by hand: add this to your project's AGENTS.md (also at $URL/connect/AGENTS.md.snippet):"
  say ""
  cat <<'LEDGER_SNIPPET'
__SNIPPET__
LEDGER_SNIPPET
}

main "$@"
"""


def _common(name: str, title: str) -> str:
    s = settings()
    url = s.board_url.rstrip("/")
    return (
        _COMMON.replace("__TITLE__", title)
        .replace("__NAME__", name)
        .replace("__URL_Q__", _sq(url))
        .replace("__TOKEN_FILE_Q__", _sq(s.client_token_file))
        .replace("__URL__", url.replace("\n", ""))
    )


def claude_code_script() -> str:
    body = (
        _CLAUDE_CODE.replace(
            "__WRITE_HOOK__\n", _heredoc("HOOKS/ledger-hook.sh", claude_code.hook_script(), "LH")
        )
        .replace(
            "__WRITE_IMPORT__\n",
            _heredoc("HOOKS/ledger-import.py", claude_code.import_script(), "LI"),
        )
        .replace("__SNIPPET__", snippet("CLAUDE.md").rstrip("\n"))
    )
    return _common("claude-code", "Sets up Claude Code to use Ledger.") + body


def codex_script() -> str:
    body = (
        _CODEX.replace(
            "__WRITE_HOOK__\n", _heredoc("HOOKS/ledger-hook.sh", codex.hook_script(), "LH")
        )
        .replace(
            "__WRITE_IMPORT__\n", _heredoc("HOOKS/ledger-import.py", codex.import_script(), "LI")
        )
        .replace("__SNIPPET__", snippet("AGENTS.md").rstrip("\n"))
    )
    return _common("codex", "Sets up Codex to use Ledger.") + body


def command(tool: str, token: str) -> str:
    """The one line Connect shows."""
    return f"curl -fsS {settings().board_url.rstrip('/')}/connect/{tool}.sh | sh -s -- {token}"
