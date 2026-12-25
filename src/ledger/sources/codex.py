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
    reply), at the line's `timestamp`;
  - the person's message in a turn (`event_msg` `user_message`'s `payload.message`, or a
    `response_item` `message` with `role` `user`), read only for the ticket ids it names;
  - `turn_context`: `payload.model`, and `event_msg` `token_count`: `payload.info.
    total_token_usage`, the session's running totals. Each reading's tokens are the change
    since the one before, so a repeated reading counts nothing.
Codex says this format isn't a stable interface, so everything else is ignored, and lines that
can't be used are skipped and counted, never fatal.

What is sent, per prompt and per finished reply: the event, the repo's folder name, the branch
name (the server keeps only the ticket id in it) and the session id; per prompt, the ticket ids
it names (`ACME-57`, written in capitals; at most three), found on this machine: the prompt's
text itself is never sent; and the token counts and model from those readings. Never anything
said.
"""

from __future__ import annotations

from .claude_code import SWEEP, TICKETS, _fill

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
# exits 0, so it can never hold a session up. On a prompt it also sends the ticket ids the
# prompt names (ACME-57), found here. Never anything said.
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
    + TICKETS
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
body = {"dir": os.path.basename(top.rstrip("/")), "branch": git("branch", "--show-current"),
        "session_id": d.get("session_id", ""), "event": event}
if event == "UserPromptSubmit":
    found = tickets_in(d.get("prompt"))  # only the ids leave this machine
    if found:
        body["tickets"] = found
body = json.dumps(body).encode()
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
    # unreachable, no network) fills itself in, and, at most every 10 minutes, other logs
    # changed lately, so a session that ended while Ledger was down gets in too.
    # Already-recorded events are skipped.
    tp="${stop#stop:}"
    imp="$(dirname "$0")/ledger-import.py"
    if [ -n "$tp" ] && [ -f "$tp" ] && [ -f "$imp" ]; then
      ( python3 "$imp" --transcript "$tp" --recent >/dev/null 2>&1 & )
    fi ;;
  esac ;;
esac
exit 0
"""
)

IMPORT = (
    r'''#!/usr/bin/env python3
"""Ledger's history importer for Codex. Reads Codex's session logs and sends, per turn, only:
when it started, when it finished, the repo folder, the branch and the session id; and per
prompt, the ticket ids it names (ACME-57; found here, the text isn't sent). Never anything said.
Safe to run again: Ledger skips what it already has.

  python3 ledger-import.py                    # every session log in $CODEX_HOME/sessions
  python3 ledger-import.py --since 2026-01-01
  python3 ledger-import.py --transcript FILE  # one session (the Stop hook does this)
  python3 ledger-import.py --recent           # logs changed lately (so does the hook)

Codex's log format isn't a stable interface: lines this can't use are skipped and counted.
"""
import argparse, glob, json, os, sys, time, urllib.request

URL = "__URL__/api/activity/batch"
USAGE_URL = "__URL__/api/usage/batch"
TURNS = {"task_started": "prompt", "task_complete": "stop"}
'''
    + _TOKEN
    + TICKETS
    + SWEEP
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


def said(d, p):
    "The person's message on this line, read only to find ticket ids in it; else None."
    if d["type"] == "event_msg" and p.get("type") == "user_message":
        return text(p.get("message"))
    if d["type"] == "response_item" and p.get("type") == "message" and p.get("role") == "user":
        parts = p.get("content") if isinstance(p.get("content"), list) else []
        found = [text(c.get("text")) for c in parts if isinstance(c, dict)]
        # Context Codex adds as a user message (<environment_context>, AGENTS.md) is left out.
        return "\n".join(t for t in found if not t.lstrip().startswith(("<", "# AGENTS.md")))
    return None


def events(path, since):
    "One session log: (events, unusable lines skipped, turn lines seen)."
    out, ctx, skipped, turns = [], None, 0, 0
    # The open turn's prompt event, the ids its message names, and whether a turn is open.
    prompt, found, open_turn = None, [], False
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
        message = said(d, p)
        if message is not None:
            found = tickets_in(message, found)  # only the ids are sent, never the text
            if prompt is not None and found:
                prompt["tickets"] = found
            continue
        kind = TURNS.get(p.get("type")) if d["type"] == "event_msg" else None
        if not kind:
            continue  # everything else in the log isn't needed
        turns += 1
        ts = text(d.get("timestamp"))
        ev = None
        if ctx is None or not ts:
            skipped += 1
        elif ts >= since:
            ev = {**ctx, "event": kind, "at": ts}
            out.append(ev)
        if kind == "prompt":
            if open_turn:
                found = []  # the turn before never finished: what its message named stays there
            # A message logged before its turn's start counts for that turn.
            prompt, open_turn = ev, True
            if ev is not None and found:
                ev["tickets"] = found
        else:
            prompt, found, open_turn = None, [], False
    return out, skipped, turns


def usage(path, since):
    "Token counts: each token_count reading's change from the one before, in the log's session."
    out, ctx, model, last = [], None, "", None
    for line in open(path, errors="replace"):
        if '"session_meta"' not in line and '"turn_context"' not in line and (
                '"token_count"' not in line):
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        p = d.get("payload") if isinstance(d, dict) else None
        if not isinstance(p, dict):
            continue
        if d.get("type") == "session_meta":
            sid = text(p.get("id")) or text(p.get("session_id"))
            if sid and (ctx is None or ctx["session_id"] == sid):
                git = p.get("git") if isinstance(p.get("git"), dict) else {}
                ctx = {"dir": folder(text(p.get("cwd"))), "branch": text(git.get("branch")),
                       "session_id": sid}
        elif d.get("type") == "turn_context":
            model = text(p.get("model")) or model
        elif d.get("type") == "event_msg" and p.get("type") == "token_count":
            info = p.get("info") if isinstance(p.get("info"), dict) else {}
            tot = info.get("total_token_usage")
            ts = text(d.get("timestamp"))
            if not isinstance(tot, dict) or not ctx or not ts:
                continue
            n = lambda k: tot.get(k) if isinstance(tot.get(k), int) else 0
            now = {"in": n("input_tokens"), "cached": n("cached_input_tokens"),
                   "write": n("cache_write_input_tokens"), "out": n("output_tokens")}
            prev = last or dict.fromkeys(now, 0)
            last = now
            if now["in"] < prev["in"]:  # the totals started over: take this reading whole
                prev = dict.fromkeys(now, 0)
            dif = {k: max(0, now[k] - prev[k]) for k in now}
            if not any(dif.values()) or ts < since or not model:
                continue
            out.append({"key": f"codex:{ctx['session_id']}:{ts}", "tool": "codex", "at": ts,
                        "model": model, "session_id": ctx["session_id"], "dir": ctx["dir"],
                        "branch": ctx["branch"],
                        # Codex's input includes what was cached and what was written to cache.
                        "input": max(0, dif["in"] - dif["cached"] - dif["write"]),
                        "cache_write_5m": dif["write"], "cache_write_1h": 0,
                        "cache_read": dif["cached"], "output": dif["out"]})
    return out


def send(url, items, key, token, optional=False):
    "Post in batches; (added, skipped), or None when Ledger couldn't take them."
    added = skipped = 0
    for i in range(0, len(items), 1000):
        body = json.dumps({key: items[i:i + 1000]}).encode()
        req = urllib.request.Request(url, data=body, method="POST", headers={
            "Authorization": "Bearer " + token, "Content-Type": "application/json"})
        try:
            r = json.load(urllib.request.urlopen(req, timeout=60))
        except urllib.error.HTTPError as e:
            if optional and e.code == 404:
                return (0, 0)  # a Ledger from before token counts: time still goes in
            why = "the token was refused" if e.code == 401 else f"HTTP {e.code}"
            print(f"ledger: {url} answered {why}. Nothing was lost; run this again once it's "
                  "fixed.", file=sys.stderr)
            return None
        except (urllib.error.URLError, OSError) as e:
            print(f"ledger: couldn't reach Ledger at {url} ({getattr(e, 'reason', e)}). Nothing "
                  "was lost: your sessions are still on disk, so run this again when it's up.",
                  file=sys.stderr)
            return None
        added, skipped = added + r["added"], skipped + r["skipped"]
    return added, skipped


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--since", default="")
    a.add_argument("--transcript", default="")
    a.add_argument("--recent", action="store_true",
                   help="also logs changed since the last sweep (at most every 10 min)")
    args = a.parse_args()
    home = os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex")
    token = ledger_token()
    logs = os.path.join(home, "sessions", "*", "*", "*", "rollout-*.jsonl")
    every = lambda: sorted(glob.glob(logs))
    files = [args.transcript] if args.transcript else [] if args.recent else every()
    got = run(files, args.since, token)
    if got is None:
        return 1
    if args.recent:
        state_file = os.path.join(home, "ledger-sweep.json")
        state, now = sweep_state(state_file), time.time()
        if now - float(state.get("tried") or 0) >= SWEEP_EVERY:
            save_sweep_state(state_file, {**state, "tried": now})
            more = [f for f in changed_lately(every(), state, now) if f not in files]
            # Codex marks each turn's end itself, so a session found mid-turn is read as is.
            swept = run(more, max(args.since, iso(now - SWEEP_DAYS * 86400)), token)
            if swept is None:
                return 1
            save_sweep_state(state_file, {"tried": now, "done": now})
            got = [a + b for a, b in zip(got, swept)]
    n, evs, added, there, unusable, used, tok = got
    print(f"{n} session logs, {evs} events: {added} added, {there} already there "
          f"or out of range; {unusable} unrecognised lines skipped; {used} token readings: "
          f"{tok} added")


def run(files, since, token):
    "Import these logs; (logs, events, added, skipped, unusable lines, readings, added), or None."
    evs, used, unusable = [], [], 0
    for f in files:
        try:
            found, skipped, turns = events(f, since)
            used += usage(f, since)
        except OSError as e:
            print(f"ledger: couldn't read {f} ({e.strerror}); skipped it", file=sys.stderr)
            continue
        if not turns:
            print(f"ledger: no turns found in {f}", file=sys.stderr)
        evs += found
        unusable += skipped
    got = send(URL, evs, "events", token)
    if got is None:
        return None
    tok = send(USAGE_URL, used, "records", token, optional=True)
    if tok is None:
        return None
    return [len(files), len(evs), got[0], got[1], unusable, len(used), tok[0]]


if __name__ == "__main__":
    sys.exit(main())
"""
)


def hook_script() -> str:
    return _fill(HOOK)


def import_script() -> str:
    return _fill(IMPORT)
