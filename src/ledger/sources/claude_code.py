"""Claude Code as an activity source: a hook for live events and an importer for history.

Both scripts are served by Ledger (`GET /api/time/hook.sh`, `GET /api/time/import.py`) with the
board's URL filled in. They hold no token: each reads it from a file on the machine, in order:
`$LEDGER_TOKEN_FILE`, the instance's `client_token_file` setting, `$CLAUDE_CONFIG_DIR/ledger-token`
when `CLAUDE_CONFIG_DIR` is set, else `~/.ledger-token`.

What is sent, per prompt and per finished reply: the event, the repo's folder name, the branch
name (the server keeps only the ticket id in it) and the session id. Per prompt, also the ticket
ids it names (`ACME-57`, written in capitals; at most three), found on this machine: the prompt's
text itself is never sent. And per reply, its token counts and model (`message.usage`, once per
message id, since a reply's counts are written on several lines), from the session's transcript
and its subagents'. Never anything said.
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

#: Ticket ids named in a prompt, shared by all four scripts. The same shape as the server's
#: `BRANCH_TICKET`, but the letters must be written in capitals (`ACME-57`, not prose like
#: "re-1"). Read on the person's machine: only the ids, at most MAX_TICKETS, are sent; the server
#: keeps those whose prefix it knows.
TICKETS = r"""
import re
TICKET_IN_PROMPT = re.compile(r"(?<![A-Za-z0-9])([A-Z][A-Z0-9]{1,9})-(\d{1,6})(?!\d)")
MAX_TICKETS = 3


def tickets_in(text, found=()):
    "The ticket ids `text` names, after those in `found`: in order, once each, at most three."
    out = list(found)
    for letters, number in TICKET_IN_PROMPT.findall(text if isinstance(text, str) else ""):
        t = f"{letters}-{int(number)}"
        if len(out) >= MAX_TICKETS:
            break
        if t not in out:
            out.append(t)
    return out
"""

#: The sweep (`--recent`), shared by both importers. After a reply the hook also re-imports other
#: transcripts changed lately, so a session whose last replies happened while Ledger was
#: unreachable, and that then ended, still gets in (#64). Cheap: at most every SWEEP_EVERY
#: seconds, and only files changed since the last sweep that got through.
SWEEP = r"""
SWEEP_DAYS = 2  # how far back a sweep looks
SWEEP_EVERY = 600  # seconds between sweeps, at most one
SWEEP_SLACK = 120  # a file written while the last sweep ran is read again


def sweep_state(path):
    try:
        with open(path) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_sweep_state(path, d):
    try:
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(d, f)
        os.replace(tmp, path)
    except OSError:
        pass


def changed_lately(paths, state, now):
    "The files changed since the last sweep that got through, at most SWEEP_DAYS back."
    after = max(now - SWEEP_DAYS * 86400, float(state.get("done") or 0) - SWEEP_SLACK)
    out = []
    for p in paths:
        try:
            if os.path.getmtime(p) >= after:
                out.append(p)
        except OSError:
            pass
    return out


def iso(t):
    import datetime
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
"""

HOOK = (
    r"""#!/bin/bash
# Ledger's activity hook for Claude Code. Runs on every prompt (UserPromptSubmit) and every
# finished reply (Stop). It sends the session's folder, branch and id in the background and
# always exits 0, so it can never hold a session up. On a prompt it also sends the ticket ids
# the prompt names (ACME-57), found here; the prompt's text is never sent.
input=$(cat)
# An automated session (e.g. one that writes the morning standup) isn't your work time.
if [ -n "${LEDGER_NO_ACTIVITY:-}" ]; then exit 0; fi
( LEDGER_HOOK_INPUT="$input" python3 - <<'PY' >/dev/null 2>&1 &
import json, os, subprocess, urllib.request
"""
    + _TOKEN
    + TICKETS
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
body = {"dir": os.path.basename(top.rstrip("/")), "branch": git("branch", "--show-current"),
        "session_id": d.get("session_id", ""), "event": d.get("hook_event_name", "")}
if body["event"] == "UserPromptSubmit":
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
# After a reply: import this session's transcript too, so anything the line above missed
# (Ledger unreachable, no network) fills itself in, and, at most every 10 minutes, other
# transcripts changed lately, so a session that ended while Ledger was down gets in too.
# Already-recorded events are skipped.
case "$input" in *'"Stop"'*)
  tp=$(printf '%s' "$input" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("transcript_path",""))' 2>/dev/null)
  imp="$(dirname "$0")/ledger-import.py"
  [ -n "$tp" ] && [ -f "$imp" ] && ( python3 "$imp" --transcript "$tp" --recent >/dev/null 2>&1 & ) ;;
esac
exit 0
"""
)

IMPORT = (
    r'''#!/usr/bin/env python3
"""Ledger's history importer for Claude Code. Reads session transcripts and sends, per turn,
only: when the user prompted, when the reply finished, the repo folder, the branch and the
session id; per prompt, the ticket ids it names (ACME-57; found here, the text isn't sent); and
per reply, its token counts and model (subagents' too). Never anything said.
Safe to run again: Ledger skips what it already has.

  python3 ledger-import.py                    # every transcript in $CLAUDE_CONFIG_DIR
  python3 ledger-import.py --since 2026-01-01
  python3 ledger-import.py --transcript FILE  # one session (the Stop hook does this)
  python3 ledger-import.py --recent           # transcripts changed lately (so does the hook)
"""
import argparse, glob, json, os, sys, time, urllib.request

URL = "__URL__/api/activity/batch"
USAGE_URL = "__URL__/api/usage/batch"
SKIP = ("<task-notification", "<local-command-stdout", "<cross-session-message", "<system-reminder",
        "<artifact-content-authored-by-others")
# Messages from automation, not the person: a finished task, another session, or the notice added
# when a long session's earlier conversation is summarized.
AUTOMATED = ("<task-notification", "<cross-session-message", "<artifact-content-authored-by-others")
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


def prompt_text(d):
    "What the person typed, read only to find ticket ids in it (context added to it is left out)."
    c = (d.get("message") or {}).get("content")
    if isinstance(c, list):
        c = [p.get("text") for p in c if isinstance(p, dict) and p.get("type") == "text"]
        return "\n".join(t for t in c if isinstance(t, str) and not t.lstrip().startswith("<"))
    return c if isinstance(c, str) else ""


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


# How far a transcript is settled: None when its last reply finished its turn, else the time of
# the last reply that did. A sweep can find a session mid-turn; what comes after waits for a later
# run, so no turn is ended early and no count is taken before it's final.
def finished_until(path):
    last = done = None
    for line in open(path, errors="replace"):
        if '"assistant"' not in line:
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        m = d.get("message")
        if d.get("type") != "assistant" or not isinstance(m, dict) or not d.get("timestamp"):
            continue
        last = m.get("stop_reason")
        if last not in (None, "tool_use"):
            done = d["timestamp"]
    return None if last not in (None, "tool_use") else (done or "")


def events(path, since, until=None):
    out, last_reply, ctx = [], None, None
    for line in open(path, errors="replace"):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        ts = d.get("timestamp")
        if not ts or ts < since or (until is not None and ts > until):
            continue
        if is_prompt(d):
            if last_reply and ctx:
                out.append({**ctx, "event": "stop", "at": last_reply})
            ctx = {"dir": folder(d.get("cwd")), "branch": d.get("gitBranch") or "",
                   "session_id": d.get("sessionId") or os.path.basename(path)[:-6]}
            ev = {**ctx, "event": "prompt", "at": ts}
            found = tickets_in(prompt_text(d))  # only the ids are sent, never the text
            if found:
                ev["tickets"] = found
            out.append(ev)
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


def usage(path, since, until=None):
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
        if until is not None and ts > until:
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
    a.add_argument("--recent", action="store_true",
                   help="also transcripts changed since the last sweep (at most every 10 min)")
    args = a.parse_args()
    cfg = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
    token = ledger_token()
    all_main = lambda: glob.glob(os.path.join(cfg, "projects", "*", "*.jsonl"))
    all_sub = lambda: glob.glob(os.path.join(cfg, "projects", "*", "*", "subagents", "*.jsonl"))
    if args.transcript:
        files = [args.transcript]
        subagents = glob.glob(os.path.join(args.transcript[:-6], "subagents", "*.jsonl"))
    elif args.recent:
        files, subagents = [], []
    else:
        files, subagents = all_main(), all_sub()
    got = run(files, subagents, args.since, {}, token)
    if got is None:
        return 1
    if args.recent:
        state_file = os.path.join(cfg, "ledger-sweep.json")
        state, now = sweep_state(state_file), time.time()
        if now - float(state.get("tried") or 0) >= SWEEP_EVERY:
            save_sweep_state(state_file, {**state, "tried": now})
            mine = set(files + subagents)
            more = [f for f in changed_lately(all_main(), state, now) if f not in mine]
            more_sub = [f for f in changed_lately(all_sub(), state, now) if f not in mine]
            since = max(args.since, iso(now - SWEEP_DAYS * 86400))
            until = {f: finished_until(f) for f in more + more_sub}
            swept = run(more, more_sub, since, until, token)
            if swept is None:
                return 1
            save_sweep_state(state_file, {"tried": now, "done": now})
            got = [a + b for a, b in zip(got, swept)]
    n, evs, added, there, used, tok = got
    print(f"{n} transcripts, {evs} events: {added} added, {there} already there "
          f"or out of range; {used} replies' token counts: {tok} added")


def run(files, subagents, since, until, token):
    "Import these transcripts; (files, events, added, skipped, replies, added), or None."
    evs, used = [], {}
    for f in files:
        try:
            evs += events(f, since, until.get(f))
        except OSError:
            continue  # gone since it was listed (Claude Code cleans up old ones)
    for f in files + subagents:
        try:
            recs = usage(f, since, until.get(f))
        except OSError:
            continue
        for rec in recs:
            used.setdefault(rec["key"], rec)  # a resumed session repeats earlier replies
    got = send(URL, evs, "events", token)
    if got is None:
        return None
    tok = send(USAGE_URL, list(used.values()), "records", token, optional=True)
    if tok is None:
        return None
    return [len(files), len(evs), got[0], got[1], len(used), tok[0]]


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
