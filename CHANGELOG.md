# Changelog

What changed in each release, newest first. Each PR adds a line under Unreleased.

## Unreleased

## 0.4.23

- **A client keeps one spelling, and can be renamed** (#108). A project given an existing client
  in other capitals joins it as spelled, instead of splitting it into a second client. New
  `ledger client rename OLD NEW` moves a client's projects and everything kept under its name
  (entered days, standup notes and updates, tracker and rounding, people, standup days,
  reminder, parent links) together, and joins a client already split by a capital.

## 0.4.22

- **A day changed after it was entered stays in view** (#106). With `unentered_days` set, an
  entered day whose work changed since (a late import, time corrected or removed) is listed
  under Needs you on Today, with its own count, and in `time_week`'s `not_entered`
  (`changed_since_entered`), even after its week has gone by, until it's entered again or kept
  as entered. Before, it showed only on its own week's Week page. A day copied from the tracker
  never shows as changed.

## 0.4.21

- **Pages run about half the queries** (#105). Each client's day, tracker and settings are
  worked out once per page read, not again for every view that asks (on the demo, the week for
  all clients went from 380 queries to about 210, and from 1,640 to about 380 with
  `round_carry` and `unentered_days`). New indexes (migration 0013) on activity times, and on time
  entries and handoffs by project and time. The sign-in check and the hook endpoints do their
  database work in a worker thread, so a large import batch no longer holds up other requests.

## 0.4.20

- **A parent client's Time page settles its sub-clients' time** (#104). Keep or Drop on a
  sub-client's possible time there answered "isn't <parent>'s time", and a stretch marked not
  billable on the parent still billed the sub-client's rows in it. Now both work for the clients
  inside it; `exclude_time` returns one row id per client in `ids`.

## 0.4.19

- **Projects without a client can be marked entered, and a client can opt out of the
  tracker** (#103). With `time_tracker` set, a day of projects without a client showed "Enter in
  …" but marking it entered failed, so it waited under Needs you for good; sessions naming no
  client got no tracker at all. Both now go by "No client". A client's tracker name saved empty
  now stays empty (its time isn't entered anywhere) instead of falling back to `time_tracker`.

## 0.4.18

- **Times without a timezone are refused** (#102). `correct_time`, `exclude_time` and
  `settle_day` took a bare `09:00` as 09:00 UTC, hours off local time, or failed with a
  TypeError; now, like `record_time`, they say a timezone is needed and save nothing.

## 0.4.17

- **Sessions running side by side no longer cut each other's time** (#101). Time was worked out
  as one stream, so a quick turn in another session ended a long reply's block, and the rest of
  that reply wasn't counted. Each session's time is now worked out on its own; where sessions
  overlap, each minute goes to the latest prompt and counts once, and switching between
  sessions within `idle_minutes` counts as before. Days with parallel sessions can gain time; a
  day already entered that this changes shows as changed since entered.

## 0.4.16

- **Work that runs past midnight counts on both days** (#100). A reply finishing after midnight,
  or replies running past it, were left out of both days (a day only looked an hour back and
  not at all ahead); now each day counts its side of midnight. With `timezone` unset, midnight
  is UTC's. A day already entered that this changes shows as changed since entered: Keep as
  entered settles it.

## 0.4.15

- **A blocked ticket's standup draft says its blocker once** (#97). When the note already says
  what it's waiting on, the blockers paragraph puts who and since in front of it ("Waiting on
  the finance lead since Wed 2:00 PM: whether rounding…"), and the notes line no longer says
  "blocked. Blocked on:".
- **Standup drafts keep what follows a colon** (#98). A ticket's note was cut at its first
  colon, often just before its point; drafts now cut at a sentence or semicolon, as before.

## 0.4.14

- **The demo shows what's new since 0.3.6, and the screenshots are retaken** (#93). `ledger
  seed-demo` now has a ticket waiting on re-approval and one waiting on another PR, a blocked
  ticket that says who it waits on and what unblocks it, prompts that name another ticket, a
  stretch of replies with no prompt, days not entered yet, and a day changed after it was
  entered. `scripts/screenshots.sh` retakes every screenshot from that data, in containers.

## 0.4.13

- **Every ticket state has a badge colour** (#94). `needs re-approval` and `waiting on PR` take
  the colour of `in review` (each waits on someone else), a state's capitals no longer matter,
  and an instance's own states get a neutral badge.
- **Less of a token made elsewhere on the board** (#95). A token set by `LEDGER_API_TOKEN` (or
  adopted from it) shows only its first 4 characters on Settings and in `ledger token list`;
  Ledger's own `ldg_` tokens show as before.

## 0.4.12

- **A change of rounding isn't a change of work** (#91). An entered day also remembers the work
  it was made from (the exact time, before rounding), and shows as changed since entered only
  when that work changes, not when an upgrade or a new rounding mode splits the same work into
  different rows. A changed day says which rows aren't as they were entered, and **Keep as
  entered** (`mark_entered` with `keep_as_entered` for sessions) leaves what's in the tracker as
  it is. Days entered before this may show as changed once; keep them as entered. Adds a column
  to entered days (runs on start).

## 0.4.11

- **Days not entered stay in view** (#87). With `unentered_days` set, days with time that aren't
  in a client's time tracker yet are listed under Needs you on Today, and in the count beside
  it, until they're entered, even after their week has gone by. `time_week` gives sessions the
  same list (`not_entered`). Off by default.

## 0.4.10

- **Session notes follow your settings** (#88). The CLAUDE.md and AGENTS.md notes Ledger serves
  (and Connect shows) list this instance's ticket states, including `needs re-approval` and
  `waiting on PR`, and say what to pass for a blocked ticket: who it waits on and since when, and
  what unblocks it, meanwhile and the ask if `free_text_allowed` includes `blockers`. Sessions'
  MCP instructions say the same. Paste the notes again to pick this up.

## 0.4.9

- **Standup notes grouped by where work stands, with blockers in full** (#73). The notes for
  questions group tickets as Merged, Waiting on review, Waiting on re-approval, Waiting on
  another PR, Blocked and In progress. Two new states say what a pull request waits on:
  `needs re-approval` and `waiting on PR`. A blocked ticket can say who it waits on (a role)
  and since when, always kept, and what unblocks it, what's happening meanwhile and the ask,
  kept if `free_text_allowed` includes `blockers`; the standup gives each blocker in full.
  Adds a column to handoffs (runs on start).

## 0.4.8

- **Tickets named in prompts** (#78). A long session on one branch put all its time on the
  branch's ticket, however the work moved. The hooks and importers now send the ticket ids a
  prompt names (found on your machine; the prompt's text is never sent), and Ledger keeps those
  from the client's own ticket families. A row whose prompts named other tickets says so on
  the Time page and in `time_day`; a new setting, `ticket_from_prompts` (off by default),
  makes counted time take the prompts' ticket instead. Adds a column to activity events (runs
  on start). Reinstall hooks with Connect to send ticket ids.

## 0.4.7

- **Unattended stretches can be flagged** (#79). A session that kept working long after the last
  prompt (a long task, a loop of tool calls) was billed for all of it, since each finished reply
  extended the block. A new setting, `unattended_minutes` (off by default, so nothing changes
  until you set it), leaves out whatever runs past that many minutes after the latest prompt
  and lists it with possible time to keep or drop, on the Time page and in `time_day`.

## 0.4.6

- **Moving a row to another ticket keeps the day's total** (#77). The Correct button filled in
  a row's billed times, which sit on whole steps, so the minutes worked past them stayed on the
  old ticket and rounding could add a step: a 45-minute day became an hour with no work added.
  It now fills in the times the row was worked. A correction that raises the day's rounded
  total by more than the minutes it added says so when it's saved and on its row.

## 0.4.5

- **Moving time leaves no crumbs on the old ticket** (#76). A correction over most of a
  computed stretch left the rest on the old ticket, and a few minutes there could take the
  day's spare rounding step: 15 minutes billed to a ticket nobody worked on. What's left, when
  it's shorter than half a rounding step, now joins the correction.
- **Two pages at once at standup time no longer fail on SQLite or MariaDB** (#82). Past the
  cutoff, the first page to show today's notes saves the draft. Two at once both tried: on
  SQLite the second failed with "database is locked", and on MariaDB it found no notes. The
  second now shows the notes it was saving. Postgres wasn't affected.

## 0.4.4

- **A correction never bills over a not-billable stretch** (#75). A stretch marked not billable
  used to lose to any correction entered after it, so correcting a morning billed the errand
  marked inside it. It now wins whichever came first. A correction that bills a rounding step or
  more over what was worked inside it says so when it's saved, on the Time page and in
  `correct_time`'s answer, and names any not-billable stretch it leaves out.

## 0.4.3

- **A burst of pages no longer locks up the database.** Most pages held one database connection
  while they waited for a second, so with enough pages opened at once (a dashboard, a link
  checker, many tabs reloading) every one waited on the others until they all failed after 30
  seconds. Each request now holds one connection at most. Present since 0.1.0.
- **`/healthz` answers on a connection of its own,** so a busy board doesn't fail its readiness
  probe while the database is fine.

## 0.4.2

- **Sessions that ended while Ledger was down get in on their own.** After a reply, the hook now
  also re-imports other transcripts changed in the last two days (subagents' too), at most every
  10 minutes and only those changed since the last time it worked, so a session whose last replies
  happened while Ledger was unreachable no longer waits for a hand-run import. A session found
  mid-turn is read up to its last finished turn. Same for Codex. By hand:
  `ledger-import.py --recent`.
- **Upgrading:** run Connect again (or download the hook and importer again) to get the new
  scripts. Codex skips a changed hook until you trust it again with `/hooks`.

## 0.4.1

- **End-of-session updates.** When you wrap up, ask the session for an update: it gets Ledger's
  record of what that session did (`session_update`), writes a short text to paste into a chat
  (done, changed on production, ready but not applied, waiting), and saves it once you approve
  (`save_session_update`). It's on Today and on past days, with a Copy button, and the next
  standup builds on it. See [session updates](docs/session-updates.md).
- **Changes, recorded as they happen.** Sessions note what they change on production, or prepare
  and leave waiting for a go-ahead (`record_change`, then `settle_change` once applied). The brief
  lists what's still waiting.
- **Which session did what.** Handoffs, decisions and questions now keep the id of the session that
  recorded them, when it's known.
- **Optional reminder,** per client (⚙ Standups, or `ledger client remind`): past the time you set,
  a session still working is told it can offer the update.
- **Upgrading:** Ledger adds two tables and a column to three others when it starts. To have
  sessions do this unasked, copy the new lines of the Connect snippet into your `CLAUDE.md` or
  `AGENTS.md`.

## 0.4.0

- **A Week page.** Everything done in a week, by client and then project: hours, AI usage at API
  prices and as a share of your subscription, and each ticket with where it stands, its latest
  update and its time. Finished tickets come first; long lists fold. It's in the sidebar above
  Time and replaces the old week view (`/time-week` takes you there). Each client's card says
  which days are in its time tracker and which aren't yet.
- **Totals that explain themselves.** When a day in the tracker differs from Ledger's own record,
  the week's total is the tracker's, with "Ledger's record" beside it. All clients, and a client
  with another inside it, now count days the same way, on the page and in the `time_week` tool:
  before, they used Ledger's record.
- Fixed: **Download CSV** under All clients gave an empty file.

## 0.3.9

- **AI usage in the sidebar.** The token page has its own place in the sidebar, below Time, and is
  now called AI usage. A day links to that day's usage, as a week already did. The address
  (`/tokens`), the CSV and the `token_use` tool keep their names.

## 0.3.8

- **Tokens and what they cost.** The importer that reads session transcripts for time now also
  sends each reply's token counts and model (never anything said), subagents included, each
  counted once. They go with the same client, project and ticket as the time. A new **Tokens**
  page (from the week view) shows any range of days per project and per model, at API prices and
  as each one's share of your subscription: what you pay per month, split by what each client
  used that month. Prices start as the published Claude API prices and are yours to edit; CSV
  export, and a `token_use` tool for sessions. See [tokens](docs/tokens.md).
- **Upgrading:** run the Connect command again on each machine so its importer sends counts,
  then run the importer once to bring in past sessions.

## 0.3.7

- **A tab icon you can find:** a bold white L on bright green, on every page including sign-in.
  Ledger had none, so browsers showed a blank one. While something needs you (the number beside
  Today), the icon has a red dot, so you can see it from any other tab.

## 0.3.6

- **The number beside Today says what it counts.** Hover over it for what's waiting ("1 decision
  to post to your tracker"); click it to go to the list. The number and the **Needs you** card
  now count the same things: suggested time from earlier weeks and the last week's unmatched
  folders were in the number but not on the card, and people a session suggested were on the
  card but not in the number.
- **Needs you is at the top of Today,** above Next, with each decision in full and a **Posted**
  button for one you put on the tracker yourself.
- **Fix: your own buttons could silently do nothing.** The hourly write limit is meant for
  sessions, but counted and stopped the user's clicks too, and Today, Standups, People and the
  week never showed the message that said so. The limit now covers sessions only, and every page
  shows what was done, or why it wasn't.
- **People is one compact list** instead of a large card each: name, role, handles and note on a
  line or two, with questions folded. Suggested people can be confirmed there too.
- New screenshots.

## 0.3.5

- **Fix: a new install didn't start.** From 0.2.0 to 0.3.4, `ledger serve` checked the sign-in
  settings before creating its tables, so on an empty database (a first `docker run`, or
  Compose) it stopped with "no such table: meta". Existing installs weren't affected. It now
  migrates first, and CI starts the real image on an empty volume, and again on the same
  volume, before anything merges.
- Names show next to roles in questions too ("ask the finance lead (Dana)").
- The standup draft says more titles as what you were doing ("caching the order list"); its notes
  for questions are short sentences.
- The demo (`ledger seed-demo`) has a people list, a suggestion waiting for you, and standup
  notes in the summary format. New screenshots, with People.

## 0.3.4

- **People, per client, optional.** Each person on a client's list can have handles on any
  service (`slack: @sam | github: sam-k | linear: …`) and a note. **Let sessions see this list**
  puts it in the brief and `standup`, so sessions can tell who a reviewer or commenter is; when
  they meet someone new they ask you, suggest the entry (`propose_person`), and add it once you
  say yes (`confirm_person`, or **Yes, add it** under Needs you).
- **People page** for clients with a list: name, role, handles, note, when they last came up in
  your standup notes, and the open questions waiting for them.
- The session instructions (`ledger connect`) describe asking before adding anyone.

## 0.3.3

- **Fix:** on a standup day, once notes were saved before the meeting time (as a morning job
  does), the Today page failed to open. It now shows "updates until" the meeting.
- **Names next to roles, optional, per client.** A people list (`role = name`) in the client's
  settings, with **Show names next to roles**: the standup notes on the board and from
  `standup` show "the platform owner (Sam)". Stored notes keep roles. Off and empty by default.

## 0.3.2

- The standup draft reads better: a title that starts with a verb is said as what you were doing
  ("worked on enabling retries", not "worked on enable retries"); a blocked ticket says why it
  was blocked (the update given when it became blocked), not a later update about something
  else; the notes for questions have one clean sentence per ticket.

## 0.3.1

- **Standups summarize the day.** The built-in draft says what the day was about overall (what
  took most of the time, what came of it, what else moved) instead of a line per ticket, and
  has **Notes for questions**, not spoken: a line per ticket (where it stands, time on it, the
  last update, what's next) and the time split, for when someone asks. No separate Wins: they
  are part of the summary. The example standup prompt writes the same shape, from `time_day`.

## 0.3.0

Checking a day takes one list and one yes.

- **`settle_day`** (MCP): the day's answers in one call: keep or drop possible time, move a
  stretch to its ticket, mark time not billable. All or nothing.
- **Possible time stays put.** Its id says which stretch it is, so it still works after the day
  is reloaded, and a dropped stretch stays dropped even when counted time around it changes.
- **Evidence with each possible block:** the last activity before it, the first after it, how
  long it was quiet, and its own prompts (not the whole session's).
- **Rows say where their ticket came from** (`ticket_from`: the branch, or entered) and when
  their minutes really fell (`worked`), on the Time page and in `time_day`.
- **Each prompt and reply counts once.** The live hook and the import recorded each one twice;
  totals don't change (checked on real days), counts and evidence do.
- The Today card says "Last worked on today at 7:28pm" (it read "Last worked on, 7:28pm").
- Docs: checking a day every day, with the week view as the backstop. The session instructions
  (`ledger connect`) describe the same check.

## 0.2.9

- Each client can have its own meeting time (Standup card ⚙, or `ledger client standup NAME --days … --time 09:00`): the
  draft updates until then and is saved as the day's notes at that time. `standup_cutoff` stays
  the default.
- The built-in draft reads like a session's: each line is the ticket's short title in bold, then
  what the session said about it; ticket ids are under Details. Notes Ledger saved itself say so.
- Bold (`**…**`) in standup notes shows as bold on the board.

## 0.2.8

- A standup draft with nothing in it (no wins, moves, plans or blockers) is no longer saved as
  the day's notes at the cutoff.
- The example standup prompt (`examples/scheduled`) writes each spoken line as the action or
  result, then one short clause of what or why, instead of a bare 15-word sentence.

## 0.2.7

- Two ticket states (#50): `approved` (its PR is approved and checks pass; Today puts it first
  and suggests merging, or asking a session to with your OK) and `merged into parent` (its PR
  went into another ticket's branch, a stack; record it with `parent`). A ticket merged into its
  parent is done when the parent is, and its own children after it. Migration 0007.
- A shortened title cuts at its last comma rather than mid-list.

## 0.2.6

- A client without standups (no tickets and no standup days of its own) no longer gets the day's
  draft saved as notes at the cutoff, nor a Standup card because of it. One rule decides whether a
  client has standups.
- Setup keeps your data in a folder you choose from the start (`-v ~/ledger:/data`; Compose:
  `LEDGER_DATA`), with a Docker volume as the alternative.
- Docs: what you can ask your assistant to do with your time (check a day against the session
  logs, enter it, copy days from a tracker, move time between projects, totals everywhere).

## 0.2.5

- Carry works from what was billed: a day already entered passes on its exact time minus what
  went into the tracker, and a day copied from the tracker (which may hold meetings Ledger never
  saw) stands on its own, so its difference never spills into the next day. Its own record is
  rounded without carry.

## 0.2.4

- The history importer no longer counts the notice Claude Code adds when a long session's earlier
  conversation is summarized as a prompt (it could make an hour of "possible time" out of it).
- A client's Projects page also lists its sub-clients' projects, marked ↳, the same set its Today
  and Time count.
- Settings says where a client's settings are now (⚙ NAME settings at the top of its pages).

## 0.2.3

- One client per page: the client is picked in the sidebar (on a phone, the top bar), and the
  others appear only in that picker, so a page or a screenshot of it names no other client. The
  count beside Today is the page's client's. Each client has an address, `/c/NAME`. All clients
  is still in the picker on Today, Time and the week.
- Sessions can read every client's time together: `time_day` and `time_week` with client `all`
  (with each client's total); entering a day stays one client at a time.

## 0.2.2

- The activity hook no longer counts a message from another session or a finished background
  task, or the reply to it, as you working (the history importer already didn't).
- The standup draft never stops mid-phrase: a shortened title doesn't end on "but not in", and a
  next step is its first clause ("Get PR #12 reviewed.").

## 0.2.1

- A prompt sent the instant a reply finished could lose both turns' time, depending on the order
  the database returned them in; the reply now always counts first.

## 0.2.0

**Upgrading from 0.1:** back up first; the database is upgraded on start (migrations 0003 to
0006). Two changes to check:
- **Rounding** is now fair by default (`round_mode = "nearest"`: a day's total to the nearest step,
  shared out across its entries). Days already entered keep what was entered. To keep the old
  per-entry rule, set `round_mode = "each"`.
- **The `toggl` setting is gone:** set `time_tracker = "Toggl"` (or the tracker per client) instead.
  The table of entered days is now `entered_days` (it was `toggl_days`), also in the JSON export.

- Settings where they're used: each client's settings open in dialogs from the page that uses
  them (⚙ settings by the client's name; ⚙ time tracker on Time and the week; ⚙ on the Standup
  card; ⚙ by a project's name), and come back to that page when saved. The Projects page is
  projects again; Settings keeps what's instance-wide. Pages don't reload under an open dialog.
- Entering time by hand: each day's Time page has its rows ready to copy in the tracker's terms and
  a Mark as entered button, so no session or browser automation is needed. Each client's tracker
  settings say how its time gets in (by hand, or a session enters it); by hand, the page suggests
  how a session could do it.
- An entered day keeps a copy of what went into the tracker and shows it first, with Ledger's own
  record folded underneath as evidence; the week counts what was billed. Days already in a
  tracker can be copied in (`mark_entered` with `entries`, migration 0005). Possible time left on
  an entered day moves to a folded "Not billed" section, kept but off the to-do list.
- Checking uncertain time against the session logs is the first step of entering a day (the
  example `check-days.md` prompt), not a weekly job.
- Rounding can carry each day's leftover minutes into the next day of the week (`round_carry`, or
  `--carry` per client), so a week stays within one step of its exact time.
- Scheduled sessions: an example runner for `claude -p` or `codex exec` with your own login
  (subscription or API key), prompts for a standup and a check of uncertain time that only
  proposes, and how to schedule them with cron, launchd or systemd and notice an expired login.
- The table of entered days is renamed `entered_days`, and the deprecated `toggl` setting is
  removed (use `time_tracker`).
- Fair rounding: a day's exact total rounds to the nearest step and is shared out across its
  entries by largest remainder, so short entries don't each round up (`round_mode`, default
  `nearest`; `up`, `down`, or `each` for the old per-entry rule). Step and mode can be set per
  client. Days already entered keep the rounding they were entered with. Entries copied from a
  tracker can be marked exact (`correct_time(..., exact=true)`) and keep their minutes.
  **Upgrading:** set `round_mode = "each"` to keep the old rule.
- Sub-clients: a client can be part of another, keeping its own views while its time also counts in
  the other's, with a subtotal per client (`ledger client parent`). Standup days per client
  (`ledger client standup`), with `standup_weekdays` as the default.
- Standup cadence: every week or every other week; a weekly or fortnightly standup covers
  everything since the last meeting; a client with its own standup days gets a standup card even
  without tickets.
- Time spent on each project over its whole life, month by month, as a page, `ledger spent` and a
  CSV; work from before tracking began can be estimated from commit history (`ledger estimate
  git`), kept apart and always marked as an estimate. Optional `history_url` links each project
  to its history elsewhere.
- Clients that don't work in tickets: tickets from branch names can be switched off per client
  (`ledger client tickets NAME --off`); the week shows time by project; Today names the project
  where there's no ticket; no standup for a client without tickets.
- Any time tracker, set per client: its name, where the time goes, project names and how entries
  read (`ledger client tracker`).
- Archive a client you've stopped working for: off the chips, Today and Time, read-only, its
  history kept and exportable.
- All clients together on Today, Time and the week, each computed on its own, with a subtotal per
  client. Pages open on the client you last picked.
- Standups: only real state changes count as moves, and the built-in draft is one short line per
  ticket. `LEDGER_NO_ACTIVITY=1` keeps an automated session out of your time.
- Time: what a long-running session does after a notification isn't counted as your turn, and one
  reply counts at most `max_reply_minutes` (90).
- Phone width: times stay in a right-hand column; Settings shows each section in full.
- The GitHub Actions and the image's base are on their current versions.

## 0.1.0

- First release.
