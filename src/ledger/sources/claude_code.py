"""Claude Code as an activity source: a hook for live events and an importer for history.

Both scripts are served by Ledger (`GET /api/time/hook.sh`, `GET /api/time/import.py`) with the
board's URL filled in. They hold no token: each reads it from a file on the machine, in order:
`$LEDGER_TOKEN_FILE`, the instance's `client_token_file` setting, `$CLAUDE_CONFIG_DIR/ledger-token`
when `CLAUDE_CONFIG_DIR` is set, else `~/.ledger-token`.

What is sent, per prompt and per finished reply: the event, the repo's folder name, the branch
name (the server keeps only the ticket id in it) and the session id. And per reply, its token
counts and model (`message.usage`, once per message id, since a reply's counts are written on
several lines), from the session's transcript and its subagents'. Never anything said.
"""

from __future__ import annotations

from ..config import settings

#: Claude Code hook event names, and the plain names the importer sends.
EVENTS = {"UserPromptSubmit": "prompt", "Stop": "stop", "prompt": "prompt", "stop": "stop"}

_TOKEN = r"""
def ledger_token():
    import os
    candidates = [os.environ.get("LEDGER_TOKEN_FILE", ""), "__TOKEN_FILE__"]
    if os.environ.get("CLAUDE_CONFIG_DIR"):
        candidates.append(os.path.join(os.environ["CLAUDE_CONFIG_DIR"], "ledger-token"))
    candidates.append(os.path.expanduser("~/.ledger-token"))
    for path in candidates:
        if path and os.path.isfile(os.path.expanduser(path)):
            return open(os.path.expanduser(path)).read().strip()
    raise SystemExit("ledger: no token file found")
"""

HOOK = (
    r"""#!/bin/bash
# Ledger's activity hook for Claude Code. Runs on every prompt (UserPromptSubmit) and every
# finished reply (Stop). It sends the session's folder, branch and id in the background and
# always exits 0, so it can never hold a session up.
input=$(cat)
# An automated session (e.g. one that writes the morning standup) isn't your work time.
if [ -n "${LEDGER_NO_ACTIVITY:-}" ]; then exit 0; fi
( LEDGER_HOOK_INPUT="$input" python3 - <<'PY' >/dev/null 2>&1 &
import json, os, subprocess, urllib.request
"""
    + _TOKEN
    + r"""
d = json.loads(os.environ.get("LEDGER_HOOK_INPUT") or "{}")
cwd = d.get("cwd") or os.getcwd()
def git(*a):
    try:
        return subprocess.run(["git", "-C", cwd, *a], capture_output=True, text=True,
                              timeout=1).stdout.strip()
    except Exception:
        return ""
# Messages from automation (a finished background task, another session) aren't the person's
# activity, nor are replies to them. Read here, on this machine; nothing of them is sent.
AUTOMATED = (
    "<task-notification",
    "<cross-session-message",
    "Another Claude session sent a message",
    "<artifact-content-authored-by-others",
)
def automated():
    if d.get("hook_event_name") == "UserPromptSubmit":
        return (d.get("prompt") or "").lstrip().startswith(AUTOMATED)
    try:
        with open(d.get("transcript_path") or "", "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 262144))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return False
    for line in reversed(lines):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("type") != "user" or e.get("toolUseResult") is not None or e.get("isSidechain"):
            continue
        o = e.get("origin")
        kind = o.get("kind") if isinstance(o, dict) else o
        return bool(kind) and kind != "human"
    return False
if automated():
    raise SystemExit
top = git("rev-parse", "--show-toplevel") or cwd
body = json.dumps({"dir": os.path.basename(top.rstrip("/")),
                   "branch": git("branch", "--show-current"),
                   "session_id": d.get("session_id", ""),
                   "event": d.get("hook_event_name", "")}).encode()
req = urllib.request.Request("__URL__/api/activity", data=body, method="POST",
                             headers={"Authorization": "Bearer " + ledger_token(),
                                      "Content-Type": "application/json"})
urllib.request.urlopen(req, timeout=2)
PY
)
# After a reply: import this session's transcript too, so anything the line above missed
# (Ledger unreachable, no network) fills itself in. Already-recorded events are skipped.
case "$input" in *'"Stop"'*)
  tp=$(printf '%s' "$input" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("transcript_path",""))' 2>/dev/null)
  imp="$(dirname "$0")/ledger-import.py"
  [ -n "$tp" ] && [ -f "$imp" ] && ( python3 "$imp" --transcript "$tp" >/dev/null 2>&1 & ) ;;
esac
exit 0
"""
)

IMPORT = (
    r'''#!/usr/bin/env python3
"""Ledger's history importer for Claude Code. Reads session transcripts and sends, per turn,
only: when the user prompted, when the reply finished, the repo folder, the branch and the
session id; and per reply, its token counts and model (subagents' too). Never anything said.
Safe to run again: Ledger skips what it already has.

  python3 ledger-import.py                    # every transcript in $CLAUDE_CONFIG_DIR
  python3 ledger-import.py --since 2026-01-01
  python3 ledger-import.py --transcript FILE  # one session (the Stop hook does this)
"""
import argparse, glob, json, os, sys, urllib.request

URL = "__URL__/api/activity/batch"
USAGE_URL = "__URL__/api/usage/batch"
SKIP = ("<task-notification", "<local-command-stdout", "<cross-session-message", "<system-reminder",
        "<artifact-content-authored-by-others")
# Messages from automation, not the person: a finished task, another session, or the notice added
# when a long session's earlier conversation is summarized.
AUTOMATED = ("<task-notification", "<cross-session-message", "<artifact-content-authored-by-others")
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


# A message the session got from automation (a finished background task, a scheduled check-in,
# another session), not from the person. The reply to it isn't the person's turn.
def automated(d):
    if d.get("type") != "user" or d.get("toolUseResult") is not None or d.get("isSidechain"):
        return False
    origin = d.get("origin")
    kind = origin.get("kind") if isinstance(origin, dict) else origin
    if kind and kind != "human":
        return True  # Claude Code says where it came from: a task, another session, a schedule
    c = (d.get("message") or {}).get("content")
    if isinstance(c, list):
        c = " ".join(p.get("text", "") for p in c if isinstance(p, dict) and p.get("type") == "text")
    return isinstance(c, str) and c.lstrip().startswith(AUTOMATED)


def is_prompt(d):
    if (d.get("type") != "user" or d.get("isMeta") or d.get("isSidechain")
            or d.get("toolUseResult") is not None):
        return False
    c = (d.get("message") or {}).get("content")
    if isinstance(c, str):
        return not c.lstrip().startswith(SKIP)
    if isinstance(c, list):
        kinds = {p.get("type") for p in c if isinstance(p, dict)}
        if automated(d):
            return False
        return bool(kinds & {"text", "image"}) and "tool_result" not in kinds
    return False


def events(path, since):
    out, last_reply, ctx = [], None, None
    for line in open(path, errors="replace"):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        ts = d.get("timestamp")
        if not ts or ts < since:
            continue
        if is_prompt(d):
            if last_reply and ctx:
                out.append({**ctx, "event": "stop", "at": last_reply})
            ctx = {"dir": folder(d.get("cwd")), "branch": d.get("gitBranch") or "",
                   "session_id": d.get("sessionId") or os.path.basename(path)[:-6]}
            out.append({**ctx, "event": "prompt", "at": ts})
            last_reply = None
        elif automated(d):
            # Whatever the session does next answers automation, not the person: their turn
            # ended with the last reply before this.
            if last_reply and ctx:
                out.append({**ctx, "event": "stop", "at": last_reply})
            last_reply, ctx = None, None
        elif d.get("type") == "assistant" and not d.get("isSidechain") and ctx:
            last_reply = ts
    if last_reply and ctx:
        out.append({**ctx, "event": "stop", "at": last_reply})
    return out


def usage(path, since):
    "Each reply's token counts, once per message id (its lines repeat them)."
    out = {}
    for line in open(path, errors="replace"):
        if '"usage"' not in line:
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        m = d.get("message")
        if d.get("type") != "assistant" or not isinstance(m, dict):
            continue
        u, mid, ts = m.get("usage"), m.get("id"), d.get("timestamp")
        if not isinstance(u, dict) or not mid or not ts or ts < since:
            continue
        model = m.get("model") or ""
        if not model or model.startswith("<"):
            continue  # Claude Code's own placeholder replies, not a model's
        cc = u.get("cache_creation") if isinstance(u.get("cache_creation"), dict) else {}
        n = lambda v: v if isinstance(v, int) and v > 0 else 0
        w5, w1 = n(cc.get("ephemeral_5m_input_tokens")), n(cc.get("ephemeral_1h_input_tokens"))
        if not cc:
            w5 = n(u.get("cache_creation_input_tokens"))  # older transcripts: one figure
        rec = {"key": "claude:" + mid, "tool": "claude", "at": ts, "model": model,
               "fast": u.get("speed") == "fast",
               "session_id": d.get("sessionId") or os.path.basename(path)[:-6],
               "dir": folder(d.get("cwd")), "branch": d.get("gitBranch") or "",
               "input": n(u.get("input_tokens")), "cache_write_5m": w5, "cache_write_1h": w1,
               "cache_read": n(u.get("cache_read_input_tokens")),
               "output": n(u.get("output_tokens"))}
        if mid in out:  # the same reply again: keep its first time, its largest counts
            old = out[mid]
            rec["at"] = old["at"]
            for k in ("input", "cache_write_5m", "cache_write_1h", "cache_read", "output"):
                rec[k] = max(rec[k], old[k])
        out[mid] = rec
    return list(out.values())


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
    args = a.parse_args()
    cfg = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
    token = ledger_token()
    if args.transcript:
        files = [args.transcript]
        subagents = glob.glob(os.path.join(args.transcript[:-6], "subagents", "*.jsonl"))
    else:
        files = glob.glob(os.path.join(cfg, "projects", "*", "*.jsonl"))
        subagents = glob.glob(os.path.join(cfg, "projects", "*", "*", "subagents", "*.jsonl"))
    evs = [e for f in files for e in events(f, args.since)]
    used = {}
    for f in files + subagents:
        for rec in usage(f, args.since):
            used.setdefault(rec["key"], rec)  # a resumed session repeats earlier replies
    got = send(URL, evs, "events", token)
    if got is None:
        return 1
    tok = send(USAGE_URL, list(used.values()), "records", token, optional=True)
    if tok is None:
        return 1
    print(f"{len(files)} transcripts, {len(evs)} events: {got[0]} added, {got[1]} already there "
          f"or out of range; {len(used)} replies' token counts: {tok[0]} added")


if __name__ == "__main__":
    sys.exit(main())
"""
)


def _fill(text: str) -> str:
    s = settings()
    return text.replace("__URL__", s.board_url.rstrip("/")).replace(
        "__TOKEN_FILE__", s.client_token_file.replace("\\", "\\\\").replace('"', "")
    )


def hook_script() -> str:
    return _fill(HOOK)


def import_script() -> str:
    return _fill(IMPORT)
