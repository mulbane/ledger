# Starting with your history

Ledger can pick up work you did before you set it up: the time from your past sessions, and
where each ticket stood. Both are safe to run more than once; nothing is counted twice.

## Time from past sessions

Your coding assistant keeps a transcript of every session on your machine. The importer reads
them and sends Ledger only when each prompt and reply happened, in which folder, and the ticket
from the branch name, the ticket ids each prompt names (found on your machine), plus each reply's
token counts ([AI usage](tokens.md)). It never sends what was said.

After connecting (Settings → Connect), run on the machine where you code:

```sh
python3 ~/.claude/hooks/ledger-import.py --since 2026-01-05     # Claude Code
python3 ~/.codex/hooks/ledger-import.py --since 2026-01-05      # Codex
```

- **How far back:** time at most `backfill_days` (60 by default); token counts from any time. Claude Code deletes transcripts after
  30 days unless you've changed `cleanupPeriodDays`, so do this soon.
- **More than one Claude Code config** (`CLAUDE_CONFIG_DIR`, e.g. one per employer): run it once
  per config, with that variable set, e.g.
  `CLAUDE_CONFIG_DIR=~/.claude-work python3 ~/.claude-work/hooks/ledger-import.py --since ...`.
  Copies of the same session in two configs are only counted once.
- **Add your projects** (Projects page), with the folder names their repos live in. Time imported
  before a project or folder is added moves to it as soon as you add it.
- **Then check each day** on the Time page. Imported history has the same gaps live tracking has:
  time outside a session (calls, reading in a browser) isn't in any transcript. Look at the
  **Possible time** each day suggests, give time without a ticket its ticket, and add meetings.

## Where each ticket stood

Ask a session to fill in the history from your tracker, for example:

> Backfill Ledger for this project from the last four weeks: for each ticket, record when it was
> started, sent to review and done, with its title.

It calls `record_handoff` with `at` set to when each change really happened (at most
`backfill_days` back). A backfill never changes a project's current next step. Your standups
and the Today page use these dates for what moved.

## After a gap

The same commands fill in time while Ledger was down or a machine was offline: see
[when Ledger isn't running](time-tracking.md#when-ledger-isnt-running).

[Back to the README](../README.md)
