# Standups and entering time

The daily standup draft, and entering time into your time tracker.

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

## Standup cadence per client

A client can have its own standup cadence: every weekday, a weekly meeting on Mondays, every
other Thursday, or none at all. Set it from the ⚙ on Today's Standup card or with:

```sh
ledger client standup NAME --days mon                                   # every Monday
ledger client standup NAME --days thu --every 2 --start 2026-01-08      # every other Thursday
ledger client standup NAME --days none                                  # no standup
ledger client standup NAME --default                                    # standup_weekdays
```

A daily standup covers the last working day; a weekly or every-other-week one covers everything
since the last meeting ("Since Mon Jan 5"). A client with its own standup days gets a standup card
even if it doesn't work in tickets.

## Clients inside clients

A client can be part of another: a product that started inside your company, or one engagement
of several for the same consulting firm. It keeps its own chip, Today, week, time spent and
standup, and its time also counts in the other client's views, with a subtotal per client. Set it
in its settings (**⚙ settings** next to the client's name on any page) or with
`ledger client parent "Globex Labs" Globex` (leave the parent out to
undo). Time trackers stay per client: each client's own time is what's entered into its tracker.

## Entering time into your time tracker

Ledger works with any time tracker (Toggl, Harvest, Clockify, Jira Tempo, your company's own)
because it never talks to the tracker itself: a session enters the time, through the browser
(e.g. Claude in Chrome) or the tracker's API with your own credentials. Ledger never holds them.

**Set up each client's tracker** from **⚙ time tracker** on its Time page or week, or with
`ledger client tracker <client> --name Harvest --where "…" --map "billing-api=Billing platform"`:
its name, where the time goes in its own words (a workspace, account or URL), the tracker's
project names where they differ from Ledger's, and how each entry's description reads
(`{ticket} {title}` by default; `{note}` and `{project}` work too). `time_tracker` sets a
default for clients without their own.

**By hand.** Nothing else is needed: each day's Time page shows the day's rows as the tracker
should get them (start, end, the tracker's project, the description) with a **Copy** button, and
**Mark as entered** once you've typed them in. Ledger keeps a copy of what went in.

**Or let a session do it** ("a session enters it" in the client's tracker settings), and ask it
to "enter yesterday's time": it reads the day with `time_day`, which
returns the tracker and, per row, start, end, minutes, the tracker's project and the description
to enter. First it checks what Ledger wasn't sure about against the session logs on that machine
(timestamps only: when you prompted, when tools ran, when a background task started and
finished), so it only asks you about what the logs can't answer. Then it settles the day with you:
- **possible time**: quick prompts with long gaps, little of it counted (keep it where the logs
  show work; what's left out isn't lost, see below);
- **time without a ticket**, with the branch it was on when that's safe to say (`dev`, `main`);
- **proposals** waiting;
- **gaps**: long stretches with nothing recorded (a meeting? work outside a session?).

It keeps or drops possible time (`settle_possible`), gives untagged time its ticket
(`correct_time`), enters the rows, checks the day's total in the tracker, and calls
`mark_entered`, which refuses a day that still has something to settle unless you've said to
enter it as it is. The Time and week pages then show the day as entered ("in Harvest"), or as
**changed since entered** if you correct it afterwards.

**What's billed and what Ledger saw are both kept.** An entered day keeps a copy of what went into
the tracker, and shows it first. Ledger's own record of the day stays underneath, folded away, as
evidence. Time that may have been work but wasn't billed moves to a folded **Not billed** section:
off the to-do list, never deleted.

**A day already in the tracker** (entered before you used Ledger, or changed there since): a
session can read the tracker's entries and call `mark_entered` with them (`entries`: start, end,
project, description). Ledger keeps that as what was billed, the week counts it, and its own
record stays as evidence; nothing else changes. The example prompt
[`check-days.md`](../examples/scheduled/prompts/check-days.md) does the checking part on its own.

[Back to the README](../README.md)
