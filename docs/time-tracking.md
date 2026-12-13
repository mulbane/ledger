# Time tracking

How Ledger turns session activity into time per ticket, and how to set it up by hand.

## Claude Code

A hook sends each prompt and each finished reply (folder name, branch, session id; never what was
said); Ledger turns them into time per ticket. The ticket comes from the branch name
(`feature/acme-42-new-invoices` → `ACME-42`), the project from the folder (`--dirs`).

```sh
mkdir -p ~/.claude/hooks
curl -fsS http://localhost:8000/api/time/hook.sh   -o ~/.claude/hooks/ledger-hook.sh
curl -fsS http://localhost:8000/api/time/import.py -o ~/.claude/hooks/ledger-import.py
chmod +x ~/.claude/hooks/ledger-hook.sh
printf '%s\n' "$LEDGER_TOKEN" > ~/.ledger-token && chmod 600 ~/.ledger-token
```

Add the hook to `~/.claude/settings.json`:

```json
{
  "hooks": {
    "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "$HOME/.claude/hooks/ledger-hook.sh"}]}],
    "Stop": [{"hooks": [{"type": "command", "command": "$HOME/.claude/hooks/ledger-hook.sh"}]}]
  }
}
```

The hook runs in the background and always exits 0, so it never holds a session up. After each
reply it also imports that session's transcript, so events missed while Ledger was unreachable
fill themselves in. To import past sessions once: `python3 ~/.claude/hooks/ledger-import.py
--since 2026-01-01` (at most `backfill_days` back). The scripts read the token from
`$LEDGER_TOKEN_FILE`, then `client_token_file`, then `$CLAUDE_CONFIG_DIR/ledger-token`, then
`~/.ledger-token`. Folders that match no project show on the Time page, where you assign them.

A ticket in a branch name (`feature/abc-42-retries` → ABC-42) counts as that ticket's time. For a
client that doesn't work in tickets (your own company, say), switch that off in its settings
(**⚙ settings** next to its name)
or with `ledger client tickets NAME --off`: its time is by project, whatever the branches are
called. A client without tickets has no standup, and its week shows time by project.

How time is counted: each minute belongs to the latest prompt's ticket; a reply extends the block
for as long as it ran, up to `max_reply_minutes` (90) from its prompt; a gap over `idle_minutes`
ends it. What a long-running session does after a notification (a background task finishing,
another session writing) isn't counted as a reply to you. Anything you enter or correct on the Time
page (or a session does with `correct_time`) wins where it overlaps, and not-billable stretches
(`exclude_time`) count as nothing.

### Rounding

Times are kept exactly; only what's shown, totalled and entered into a tracker is rounded, in
steps of `round_minutes` (15 by default; 1, 5, 6, 10, 15 and 30 are common). How it rounds is
`round_mode`:

- `nearest` (the default) rounds fairly: the day's exact total goes to the nearest step, and those
  steps are shared out across the day's entries by largest remainder. The rows always add up to
  the day's total, which stays within one step of the exact time, and seven 9-minute stretches
  bill as an hour, not 1h 45m.
- `up` or `down` round the day's total that way, shared out the same.
- `each` rounds every entry on its own to the nearest step (the rule before 0.2).

With **carry** on (`round_carry`, or the checkbox), each day's leftover (exact minus billed) goes
into the next day's rounding, Monday to Sunday: a day 7 minutes under makes the next day's total
7 minutes more before it's rounded, so the week stays within one step of the exact week, not only
each day. A day already entered keeps what was entered, and the carry continues from it.

Set these per client from **⚙ time tracker** on its Time page or week, or with
`ledger client tracker NAME --round 6 --round-mode nearest --carry`. The Time page shows the exact total
next to the rounded one. A day already entered into the tracker keeps the rounding it was entered
with, so changing the rule doesn't show it as changed.

A day entered into the tracker before Ledger knew about it can be copied in exactly: correct each
of the tracker's entries with `correct_time(..., exact=true)`, exclude the rest, and mark the day
entered. Exact entries keep their minutes and aren't rounded, so Ledger matches the tracker to the
minute.

## Codex

The same as Claude Code: a hook sends each prompt and each finished reply (folder name, branch,
session id; never what was said), and an importer fills in history from Codex's session logs.
**Settings → Connect** sets both up. By hand:

```sh
mkdir -p ~/.codex/hooks
curl -fsS http://localhost:8000/api/time/codex-hook.sh   -o ~/.codex/hooks/ledger-hook.sh
curl -fsS http://localhost:8000/api/time/codex-import.py -o ~/.codex/hooks/ledger-import.py
chmod +x ~/.codex/hooks/ledger-hook.sh
printf '%s\n' "$LEDGER_TOKEN" > ~/.codex/ledger-token && chmod 600 ~/.codex/ledger-token
```

Add the hook to `~/.codex/hooks.json` (or `$CODEX_HOME/hooks.json`), keeping any hooks already
there:

```json
{
  "hooks": {
    "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "/home/you/.codex/hooks/ledger-hook.sh", "timeout": 30}]}],
    "Stop": [{"hooks": [{"type": "command", "command": "/home/you/.codex/hooks/ledger-hook.sh", "timeout": 30}]}]
  }
}
```

**Then trust the hooks, once:** open Codex and type `/hooks`, and approve Ledger's two hooks.
Codex skips new or changed hooks until you do, so time tracking starts after that. Connect prints
this step too; it doesn't do it for you, since the trust step is Codex's own safety check.

As with Claude Code, the hook runs in the background and always exits 0, and after each reply it
imports that session's log. To import past sessions once:
`python3 ~/.codex/hooks/ledger-import.py --since 2026-01-01` (at most `backfill_days` back). It
reads every `sessions/YYYY/MM/DD/rollout-*.jsonl` under `$CODEX_HOME` (else `~/.codex`), and
takes each turn's start and finish (`task_started`, `task_complete`), with the folder and branch
from the log's `session_meta`. Codex says this log format isn't a stable interface: lines the
importer can't use are skipped and counted in what it prints, and a log with no turns it
recognises is named, so a format change shows instead of silently losing time.

Codex has its own token file: `$LEDGER_TOKEN_FILE` if set, else `$CODEX_HOME/ledger-token`
(`~/.codex/ledger-token`). Connect never writes Claude Code's token file when it sets up Codex,
or the other way round, so with both on one machine each keeps its own token, and revoking one
doesn't stop the other. (`client_token_file` is for Claude Code only.)

## Possible time, and time without a ticket

Ledger counts a prompt until its reply finishes, and a gap longer than `idle_minutes` ends the
stretch. So quick questions with long gaps between them (you're reading, testing or reviewing
while the session waits) count for very little. When prompts were no more than
`possible_gap_minutes` apart but little was counted, the Time page shows that stretch as
**possible time**: keep it, with its ticket or another, or drop it. Nothing counts until you
keep it, and a dropped one isn't suggested again.

Time on a branch without a ticket (say `dev`) shows as **No ticket · on `dev`**. Only common base
branch names are kept (`main`, `dev`, `develop`…); any other branch without a ticket shows as
"a branch without one", since branch names can describe the work. Use **Correct** to give it a
ticket.

Time in a folder that matches no project waits on the Time page under folders not matched. When
you add the project, or add the folder to one, that time moves to it by itself.

Starting out, or after time away? See [starting with your history](backfill.md).

## Time spent on a project, and before tracking began

Each project's page has **Time spent**: tracked hours month by month since tracking began, the
first and last day worked, and a CSV of every stretch. It answers "how much time went into this?"
for a client, a partner or an investor. `ledger spent NAME` prints the same.

Work from before you used Ledger can be estimated from commit times. Only your own commits:

```sh
git -C path/to/repo log --all --no-merges --author="you@example.com" --format=%aI \
  | ledger estimate git NAME
```

Commits less than two hours apart make one stretch, counted from half an hour before its first
commit (`--gap` and `--lead` change both). Only days before the project's first tracked activity
are estimated, so nothing is counted twice, and running it again replaces the last estimate.
Estimates are never billed and never on the Time page: they show only in Time spent and its CSV,
always marked "estimated from git". `ledger estimate clear NAME` removes them.

Set `history_url` (e.g. `https://tracker.example.com/p/{project}`) to link Time spent to each
project's history elsewhere.

## Automated sessions

A session started by a schedule or a script (say, one that writes the morning standup) isn't
your work time. Run it with `LEDGER_NO_ACTIVITY=1` in its environment and the hooks record
nothing; run it without saving its transcript (`claude -p --no-session-persistence`) so the
importer never finds it either.

## When Ledger isn't running

Your sessions carry on as normal; nothing waits for Ledger. While it's off:

- **Time** isn't lost. The hook fails quietly, and the next time a session replies with Ledger
  running, that session's whole transcript is imported. Sessions that ended while Ledger was off
  aren't imported on their own: once it's back, run
  `python3 ~/.claude/hooks/ledger-import.py --since <the day it stopped>` (for Codex,
  `python3 ~/.codex/hooks/ledger-import.py --since <the day it stopped>`).
  Claude Code deletes old transcripts (after 30 days by default, `cleanupPeriodDays`), so do it
  before then.
- **Briefs and handoffs** need Ledger: the session's MCP calls fail and it carries on without
  them. Ask the session to hand off again once Ledger is back.

Your data is untouched while it's off: it lives in the `ledger-data` volume (or the database you
set), not in the container. `docker start ledger` brings it back.

[Back to the README](../README.md)
