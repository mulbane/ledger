# Time tracking

Ledger turns your sessions' activity into time per ticket: a hook sends each prompt and each
finished reply (the folder, the branch and the session id, and with a prompt the ticket ids it
names; never what was said), and Ledger works out the time from them. **Settings → Connect** sets the hook up; doing it by hand is
[below](#setting-up-the-hooks-by-hand).

## How time is counted

The project comes from the folder (each project lists its folders), the ticket from the branch
name (`feature/acme-42-new-invoices` → ACME-42; a client that doesn't work in tickets can switch
that off, see [clients](clients.md#tickets-from-branch-names)).

Each minute belongs to the latest prompt's ticket. A reply extends the block for as long as it
ran, up to `max_reply_minutes` (90) from its prompt, and a gap over `idle_minutes` (20) ends it. A
block that runs past midnight counts up to midnight on one day and from it on the next. Sessions
running side by side are worked out one by one, so a quick turn in one doesn't cut another's
long reply short; where they overlap, each minute goes to the latest prompt and counts once. What a long-running session does after a notification (a background task finishing,
another session writing) isn't counted as a reply to you. Anything you enter or correct on the Time
page (or a session does with `correct_time`) wins where it overlaps, and not-billable stretches
(`exclude_time`) count as nothing; their times need a timezone (`09:00` alone is refused,
not read as UTC). A not-billable stretch wins over a correction whichever came
first, so correcting a morning never bills the errand marked inside it (remove the not-billable
stretch if it was work after all); only a day copied from the tracker keeps its minutes over an
earlier one. When a correction bills a rounding step or more over what was worked inside it,
the Time page and `correct_time` say so ("It bills 3h 00m; 1h 40m was worked inside it"), and
they name any not-billable stretch it leaves out. It still bills what you entered: saying so is
all it does. A correction that cuts a computed stretch short leaves no crumbs: if what's left
of it is shorter than half a rounding step (say 4 minutes), it joins the correction, rather
than standing on the old ticket where rounding could make it a whole step.

The Correct button fills in the times a row was worked, not the whole steps it's billed on, so
moving a row to another ticket moves exactly its minutes and the day's total stays put
(sessions do the same with the `worked` times `time_day` gives). When a correction raises the
day's rounded total by more than the minutes it added, it says so when it's saved and on its
row ("raised the day's total 0h 15m through rounding").

## Possible time, and time without a ticket

So quick questions with long gaps between them (you're reading, testing or reviewing
while the session waits) count for very little. When prompts were no more than
`possible_gap_minutes` apart but little was counted, the Time page shows that stretch as
**possible time**: keep it, with its ticket or another, or drop it. Nothing counts until you
keep it, and a dropped one isn't suggested again, even if the day's time changes around it. Each
one says what to decide from: the last activity before it, the next after it, and how long it
was quiet.

**Unattended stretches** (off by default). A session can keep working long after the last
prompt (a long task, a loop of tool calls), and each finished reply extends the block, so all
of it is billed though nobody may have been there. Set `unattended_minutes` (say 30) and
whatever runs past that many minutes after the latest prompt, with no new one, is left out of
the day and listed with possible time ("12 replies with no prompt since 2:00 PM"): keep it
and it bills, drop it and it doesn't. The first `unattended_minutes` after each prompt still
count as usual.

**Where a row's ticket comes from.** Counted time takes its ticket from the branch that was
checked out, which isn't always what the work was (reviewing someone else's pull request,
a quick unrelated fix). Those rows say "ticket from the branch"; check them when you check the
day. A billed row sits on whole steps, so it also says when its minutes really fell ("worked
4:50–5:05pm" on a 4:45–5:00 row): that work is already counted.

**Tickets named in prompts.** A long session can stay on one branch while the work moves
between tickets. The hook reads ticket ids in your prompts on your machine (`ACME-57`, written
in capitals) and sends only those ids, never what you wrote. Ledger keeps one only if it's
from a ticket family the client already has (so `UTF-8` isn't a ticket), and it holds for the
session's next prompts until another is named or the branch's ticket changes. By default
nothing is counted differently: a row whose prompts named other tickets says so ("prompts
named ACME-57, ACME-61"), so you can move it before entering the day. Set
`ticket_from_prompts = true` and counted time takes the prompts' ticket instead, falling back
to the branch's; those rows say "from prompts". Hooks installed before 0.4.8 send no ids:
reinstall them with Connect to pick this up.

**Checking a day, every day.** Ask a connected session to check the day before it's entered:
it reads `time_day`, looks up what you were doing around each uncertain stretch and each
branch-only row in its own session log, and shows you one list with a suggestion for each (keep,
drop, or move to another ticket). Say yes, or fix what's wrong, and it applies the lot at once
(`settle_day`). [The week](#the-week) is the backstop: it shows any day not entered yet, or
changed since it was entered. With `unentered_days` set (say 14), a day with time that isn't in
the client's tracker yet stays under **Needs you** on Today, with the count beside it, until it's
entered, even after its week has gone by; sessions get the same list from `time_week`
(`not_entered`). So does an entered day whose work changed since (a late import, say), as
**Changed since entered**, until it's entered again or you **Keep as entered** on its page. A day you won't enter leaves the list once its time is removed or marked not
billable.

Time on a branch without a ticket (say `dev`) shows as **No ticket · on `dev`**. Only common base
branch names are kept (`main`, `dev`, `develop`…); any other branch without a ticket shows as
"a branch without one", since branch names can describe the work. Use **Correct** to give it a
ticket.

Time in a folder that matches no project waits on the Time page under folders not matched. When
you add the project, or add the folder to one, that time moves to it by itself.

Starting out, or after time away? See [starting with your history](backfill.md).

## The week

**Week** in the sidebar (`/week`) shows everything done from Monday to Sunday, for one client or
all of them: hours, tickets finished, [AI usage](tokens.md), and each day with its time and any
proposals to review. Below that is a card per client, then its projects, with one row per ticket:

- **Its state** at the end of the week, **the latest update** a session recorded that week, and its
  hours. Finished tickets come first, then the rest by hours; after six, the others fold into one
  line. Time without a ticket folds too.
- **Which days are in the client's time tracker**, which aren't yet, and which changed since.
- A client inside another is in its parent's card and counts in its total.

A day that's in the tracker counts in the totals as it is there. Projects and tickets show
Ledger's own record, so when the two differ, **Ledger's record** is shown beside the total. With
**All clients**, folders that match no project are listed at the end.

## Rounding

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
each day. A day already entered keeps what was entered, and the carry continues from what was
billed that day. A day copied from the tracker (which may hold meetings Ledger never saw) stands on
its own: the carry starts again after it.

Set these per client from **⚙ time tracker** on its Time or Week page, or with
`ledger client tracker NAME --round 6 --round-mode nearest --carry`. The Time page shows the exact total
next to the rounded one. A day already entered into the tracker keeps the rounding it was entered
with, so changing the rule doesn't show it as changed.

## Entering time into your tracker

Ledger never talks to your tracker itself. Set up each client's tracker (its name, its project
names, how entries read) in [its settings](clients.md#its-time-tracker); then:

**By hand.** Nothing else is needed: each day's Time page shows the day's rows as the tracker
should get them (start, end, the tracker's project, the description) with a **Copy** button, and
**Mark as entered** once you've typed them in. Ledger keeps a copy of what went in.

**Or let a session do it** (choose "a session enters it" in the tracker settings), through the
browser (e.g. Claude in Chrome) or the tracker's API, and ask it to "enter yesterday's time". It
reads the day with `time_day`, which returns the tracker and, per row, the times, minutes, the
tracker's project and the description. (`time_day` and `time_week` with client `all` read every
client's time together, with each client's total: handy for "how much did I work this week?") First it checks what Ledger wasn't sure about against the
session logs on that machine (timestamps only), so it only asks you what the logs can't answer.
Then it settles the day with you (possible time, time without a ticket, proposals waiting, long
gaps), enters the rows, checks the day's total in the tracker, and calls `mark_entered`, which
refuses a day that still has something to settle unless you've said to enter it as it is.

**What's billed and what Ledger saw are both kept.** An entered day shows what went into the
tracker first ("In Harvest"), with Ledger's own record folded underneath as evidence; it shows as
**changed since entered** if you correct it afterwards. Only a change of work counts: the same
work rounded differently (a new rounding mode, or an upgrade that rounds differently) leaves the
day as entered. A changed day says which of Ledger's rows aren't as they were entered; if what's
in the tracker is right, **Keep as entered** (or a session's `mark_entered` with
`keep_as_entered`) leaves it as it is and stops showing it as changed. Days entered before 0.4.12
don't know their work yet, so an upgrade can still show one as changed once: keep it as entered.
Time that may have been work but wasn't billed moves to a folded **Not billed** section: off the
to-do list, never deleted.

**A day already in the tracker** (entered before you used Ledger, or changed there since): a
session can read the tracker's entries and call `mark_entered` with them (`entries`: start, end,
project, description). Ledger keeps that as what was billed, the week counts it, and its own record
stays as evidence; nothing else changes. To match single entries instead, `correct_time(...,
exact=true)` keeps an entry's exact minutes, unrounded.

## Asking your assistant

Any session connected to Ledger can work with your time, not only record it. Ask in your own
words; it shows what it would change and waits for your OK before changing anything. For example:

- **"Were the gaps on Tuesday really work?"** It reads that day (`time_day`) and the session logs on
  that machine (timestamps only), and says which uncertain stretches were work and which weren't,
  so you only answer what the logs can't.
- **"Put Wednesday into Clockify"** (whatever the client's tracker is): it settles the day with
  you, enters it through the browser or the tracker's API, checks the total there, and marks it
  entered (see above).
- **"Bring in what's already in our timesheet for March 2."** For a day entered before Ledger knew
  about it: it reads the tracker's entries and keeps them as what was billed, with Ledger's record
  as evidence.
- **"That hour after lunch was the mobile app, not billing."** It moves the stretch: not billable
  where it was, recorded on the right project, nothing counted twice.
- **"What's my total across clients this month?"** `time_week` (or `time_day`) with client `all`,
  each client's total.

To have one run on a schedule instead (a standup each morning, say), see
[scheduled sessions](scheduled-sessions.md).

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

## Setting up the hooks by hand

### Claude Code

**Settings → Connect** does all of this; by hand:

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
fill themselves in. At most every 10 minutes it also re-imports other transcripts changed since
the last time that worked (subagents' too, at most two days back), so a session that ended while
Ledger was down gets in with the next reply anywhere (`ledger-import.py --recent`; it keeps its
place in `ledger-sweep.json` beside the token). A session it finds mid-turn is read up to its last
finished turn, and the rest on a later run. To import past sessions once: `python3 ~/.claude/hooks/ledger-import.py
--since 2026-01-01` (at most `backfill_days` back). The scripts read the token from
`$LEDGER_TOKEN_FILE`, then `client_token_file`, then `$CLAUDE_CONFIG_DIR/ledger-token`, then
`~/.ledger-token`. Folders that match no project show on the Time page, where you assign them.

### Codex

The same as Claude Code: a hook sends each prompt and each finished reply (folder name, branch,
session id, and with a prompt the ticket ids it names; never what was said), and an importer
fills in history from Codex's session logs.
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
imports that session's log, and at most every 10 minutes other logs changed lately
(`--recent`, in `$CODEX_HOME/ledger-sweep.json`). To import past sessions once:
`python3 ~/.codex/hooks/ledger-import.py --since 2026-01-01` (at most `backfill_days` back). It
reads every `sessions/YYYY/MM/DD/rollout-*.jsonl` under `$CODEX_HOME` (else `~/.codex`), and
takes each turn's start and finish (`task_started`, `task_complete`), with the folder and branch
from the log's `session_meta` and the ticket ids your message in that turn names. Codex says
this log format isn't a stable interface: lines the importer can't use are skipped and counted in what it prints, and a log with no turns it
recognises is named, so a format change shows instead of silently losing time.

Codex has its own token file: `$LEDGER_TOKEN_FILE` if set, else `$CODEX_HOME/ledger-token`
(`~/.codex/ledger-token`). Connect never writes Claude Code's token file when it sets up Codex,
or the other way round, so with both on one machine each keeps its own token, and revoking one
doesn't stop the other. (`client_token_file` is for Claude Code only.)

## Automated sessions

A session started by a schedule or a script (say, one that writes the morning standup) isn't
your work time. Run it with `LEDGER_NO_ACTIVITY=1` in its environment and the hooks record
nothing; run it without saving its transcript (`claude -p --no-session-persistence`) so the
importer never finds it either.

## When Ledger isn't running

Your sessions carry on as normal; nothing waits for Ledger. While it's off:

- **Time** isn't lost. The hook fails quietly, and the next time a session replies with Ledger
  running, that session's whole transcript is imported, and so are the other sessions changed in
  the last two days, including ones that ended while Ledger was off. If it was off for longer, or
  no session has replied since, run
  `python3 ~/.claude/hooks/ledger-import.py --since <the day it stopped>` (for Codex,
  `python3 ~/.codex/hooks/ledger-import.py --since <the day it stopped>`).
  Claude Code deletes old transcripts (after 30 days by default, `cleanupPeriodDays`), so do it
  before then.
- **Briefs and handoffs** need Ledger: the session's MCP calls fail and it carries on without
  them. Ask the session to hand off again once Ledger is back.

Your data is untouched while it's off: it lives in the `ledger-data` volume (or the database you
set), not in the container. `docker start ledger` brings it back.

[Back to the README](../README.md)
