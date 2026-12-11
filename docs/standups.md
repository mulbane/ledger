# Standups and Toggl

The daily standup draft, and handing time to Toggl.

**What it's written from.** Each time a session records a handoff it says, in one plain sentence,
what changed and why it matters (`update`), and the ticket's real next step. That's what the
standup says: "ACME-42, Retry webhooks: webhooks now retry three times with backoff; the PR is
up", not "ACME-42: sent to review". Where no session gave an update, Ledger falls back to the
state and roughly how long was spent.

On each standup day (`standup_weekdays`) Ledger keeps a draft for each client, short enough to say
in under a minute: **Wins** (tickets done or sent to review on the last working day),
**Yesterday** (the tickets with the most time, roughly how long), **Today** (a review to follow
up, the ticket in progress, what's next) and **Blockers**. It's on the Today page with a Copy
button. At `standup_cutoff` the draft is saved as that day's notes. Ask a session for "today's
standup": it calls `standup`, writes it up with the tracker's titles, and saves it with
`save_standup` once you approve it. Past notes are on the Standups page, and each new standup
starts from the last one's Today.

## The Toggl flow (or any time tracker)

Ledger doesn't talk to Toggl itself, so this works the same for Harvest, Clockify, Jira Tempo or
anything else a session can reach, through the browser (e.g. Claude in Chrome) or the tracker's
own API with your credentials; Ledger never holds them. Ask a session to "enter yesterday into
Toggl": it reads the day with `time_day` (start, end, minutes, project and ticket per row, in
quarter hours).

**First it settles the day with you.** `time_day` lists what's uncertain:
- **possible time**: quick prompts with long gaps, little of it counted (keep or drop it);
- **time without a ticket**, with the branch it was on when that's safe to say (`dev`, `main`);
- **proposals** waiting;
- **gaps**: long stretches with nothing recorded (a meeting? work outside a session?).

The session asks you about each, keeps or drops possible time (`settle_possible`), gives
untagged time its ticket (`correct_time`), then enters the rows and calls `mark_entered`.
`mark_entered` refuses a day that still has possible time, untagged time or proposals, unless
you've said to enter it as it is. The Time and week pages then show
the day as in Toggl, or as **changed since entered** if you correct it afterwards. Proposals a
session made with `record_time` (a call, a meeting) wait on the Time page for you to keep or
drop. Turn the flow off with `toggl = false`.

[Back to the README](../README.md)
