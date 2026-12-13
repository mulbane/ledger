"""Codex as an activity source: a hook for live events and an importer for history.

Both scripts are served by Ledger (`GET /api/time/codex-hook.sh`, `GET /api/time/codex-import.py`)
with the board's URL filled in. They hold no token: each reads it from Codex's own token file,
`$LEDGER_TOKEN_FILE` if set, else `$CODEX_HOME/ledger-token` (`~/.codex/ledger-token`). It is
never Claude Code's file, so connecting both tools on one machine, or revoking one tool's token,
leaves the other working.

The hook runs from Codex's `hooks.json` on `UserPromptSubmit` (a prompt) and `Stop` (a finished
reply). Codex runs user-level hooks only after the user trusts them once with `/hooks`.

The importer reads Codex's session logs (`$CODEX_HOME/sessions/YYYY/MM/DD/rollout-*.jsonl`). Each
line is `{"timestamp", "type", "payload"}`. It uses only:
  - `session_meta`: `payload.id`, `payload.cwd` and `payload.git.branch`;
  - `event_msg` with `payload.type` `task_started` (a prompt) and `task_complete` (a finished
    reply), at the line's `timestamp`.
Codex says this format isn't a stable interface, so everything else is ignored, and lines that
can't be used are skipped and counted, never fatal.

What is sent, per prompt and per finished reply: the event, the repo's folder name, the branch
name (the server keeps only the ticket id in it) and the session id. Never anything said.
"""

from __future__ import annotations

from .claude_code import _fill

_TOKEN = r"""
def ledger_token():
    import os
    home = os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex")
    for path in (os.environ.get("LEDGER_TOKEN_FILE", ""), os.path.join(home, "ledger-token")):
        if path and os.path.isfile(os.path.expanduser(path)):
            return open(os.path.expanduser(path)).read().strip()
    raise SystemExit("ledger: no token file found")
"""

HOOK = (
    r"""#!/bin/bash
# Ledger's activity hook for Codex. Runs on every prompt (UserPromptSubmit) and every finished
# reply (Stop). It sends the session's folder, branch and id in the background and always
# exits 0, so it can never hold a session up. Never anything said.
input=$(cat)
# An automated session (e.g. one that writes the morning standup) isn't your work time.
if [ -n "${LEDGER_NO_ACTIVITY:-}" ]; then
  case "$input" in *'"Stop"'*) printf '{}\n' ;; esac  # Codex needs JSON from a Stop hook
  exit 0
fi
( LEDGER_HOOK_INPUT="$input" python3 - <<'PY' >/dev/null 2>&1 &
import json, os, subprocess, urllib.request
"""
    + _TOKEN
    + r"""
d = json.loads(os.environ.get("LEDGER_HOOK_INPUT") or "{}")
event = d.get("hook_event_name", "")
if event not in ("UserPromptSubmit", "Stop"):
    raise SystemExit(0)
cwd = d.get("cwd") or os.getcwd()
def git(*a):
    try:
        return subprocess.run(["git", "-C", cwd, *a], capture_output=True, text=True,
                              timeout=1).stdout.strip()
    except Exception:
        return ""
top = git("rev-parse", "--show-toplevel") or cwd
body = json.dumps({"dir": os.path.basename(top.rstrip("/")),
                   "branch": git("branch", "--show-current"),
                   "session_id": d.get("session_id", ""),
                   "event": event}).encode()
req = urllib.request.Request("__URL__/api/activity", data=body, method="POST",
                             headers={"Authorization": "Bearer " + ledger_token(),
                                      "Content-Type": "application/json"})
urllib.request.urlopen(req, timeout=2)
PY
)
case "$input" in *Stop*)
  stop=$(printf '%s' "$input" | python3 -c '
import json, sys
d = json.load(sys.stdin)
if d.get("hook_event_name") == "Stop":
    print("stop:" + (d.get("transcript_path") or ""))' 2>/dev/null)
  case "$stop" in stop:*)
    # Codex needs JSON from a Stop hook; an empty object changes nothing.
    printf '{}\n'
    # Then import this session's log too, so anything the line above missed (Ledger
    # unreachable, no network) fills itself in. Already-recorded events are skipped.
    tp="${stop#stop:}"
    imp="$(dirname "$0")/ledger-import.py"
    if [ -n "$tp" ] && [ -f "$tp" ] && [ -f "$imp" ]; then
      ( python3 "$imp" --transcript "$tp" >/dev/null 2>&1 & )
    fi ;;
  esac ;;
esac
exit 0
"""
)

IMPORT = (
    r'''#!/usr/bin/env python3
"""Ledger's history importer for Codex. Reads Codex's session logs and sends, per turn, only:
when it started, when it finished, the repo folder, the branch and the session id. Never
anything said. Safe to run again: Ledger skips what it already has.

  python3 ledger-import.py                    # every session log in $CODEX_HOME/sessions
  python3 ledger-import.py --since 2026-01-01
  python3 ledger-import.py --transcript FILE  # one session (the Stop hook does this)

Codex's log format isn't a stable interface: lines this can't use are skipped and counted.
"""
import argparse, glob, json, os, sys, urllib.request

URL = "__URL__/api/activity/batch"
TURNS = {"task_started": "prompt", "task_complete": "stop"}
'''
    + _TOKEN
    + r"""

def folder(cwd):
    d = cwd or ""
    while d and d != "/":
        if os.path.exists(os.path.join(d, ".git")):
            return os.path.basename(d)
        d = os.path.dirname(d)
    return os.path.basename((cwd or "").rstrip("/"))


def text(v):
    return v if isinstance(v, str) else ""


def events(path, since):
    "One session log: (events, unusable lines skipped, turn lines seen)."
    out, ctx, skipped, turns = [], None, 0, 0
    for line in open(path, errors="replace"):
        if not line.strip():
            continue
        try:
            d = json.loads(line)
        except ValueError:
            skipped += 1
            continue
        p = d.get("payload") if isinstance(d, dict) else None
        if not isinstance(p, dict) or not isinstance(d.get("type"), str):
            skipped += 1
            continue
        if d["type"] == "session_meta":
            sid = text(p.get("id")) or text(p.get("session_id"))
            if not sid:
                skipped += 1
            elif ctx is None or ctx["session_id"] == sid:  # the log's own session, not a parent's
                git = p.get("git") if isinstance(p.get("git"), dict) else {}
                ctx = {"dir": folder(text(p.get("cwd"))), "branch": text(git.get("branch")),
                       "session_id": sid}
            continue
        kind = TURNS.get(p.get("type")) if d["type"] == "event_msg" else None
        if not kind:
            continue  # everything else in the log isn't needed
        turns += 1
        ts = text(d.get("timestamp"))
        if ctx is None or not ts:
            skipped += 1
        elif ts >= since:
            out.append({**ctx, "event": kind, "at": ts})
    return out, skipped, turns


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--since", default="")
    a.add_argument("--transcript", default="")
    args = a.parse_args()
    home = os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex")
    token = ledger_token()
    files = ([args.transcript] if args.transcript else
             sorted(glob.glob(os.path.join(home, "sessions", "*", "*", "*", "rollout-*.jsonl"))))
    evs, unusable = [], 0
    for f in files:
        try:
            found, skipped, turns = events(f, args.since)
        except OSError as e:
            print(f"ledger: couldn't read {f} ({e.strerror}); skipped it", file=sys.stderr)
            continue
        if not turns:
            print(f"ledger: no turns found in {f}", file=sys.stderr)
        evs += found
        unusable += skipped
    added = skipped = 0
    for i in range(0, len(evs), 1000):
        body = json.dumps({"events": evs[i:i + 1000]}).encode()
        req = urllib.request.Request(URL, data=body, method="POST", headers={
            "Authorization": "Bearer " + token, "Content-Type": "application/json"})
        try:
            r = json.load(urllib.request.urlopen(req, timeout=60))
        except urllib.error.HTTPError as e:
            why = "the token was refused" if e.code == 401 else f"HTTP {e.code}"
            print(f"ledger: {URL} answered {why}. Nothing was lost; run this again once it's "
                  "fixed.", file=sys.stderr)
            return 1
        except (urllib.error.URLError, OSError) as e:
            print(f"ledger: couldn't reach Ledger at {URL} ({getattr(e, 'reason', e)}). Nothing "
                  "was lost: your sessions are still on disk, so run this again when it's up.",
                  file=sys.stderr)
            return 1
        added, skipped = added + r["added"], skipped + r["skipped"]
    print(f"{len(files)} session logs, {len(evs)} events: {added} added, "
          f"{skipped} already there or out of range; {unusable} unrecognised lines skipped")


if __name__ == "__main__":
    sys.exit(main())
"""
)


def hook_script() -> str:
    return _fill(HOOK)


def import_script() -> str:
    return _fill(IMPORT)
