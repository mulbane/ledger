# Standups

A standup short enough to say out loud, ready on Today before the meeting.

**What it's written from.** Each time a session records a handoff it says, in one plain sentence,
what changed and why it matters (`update`), and the ticket's real next step. That's what the
standup says: "ACME-42, Retry webhooks: webhooks now retry three times with backoff; the PR is
up", not "ACME-42: sent to review". Where no session gave an update, Ledger falls back to the
state and roughly how long was spent.

**The draft.** On each standup day Ledger keeps a draft for each client on the Today page, with a
Copy button. It says what the day was about overall rather than walking through tickets:
**Yesterday** leads with what took most of the time and what came of it ("**Most of yesterday
went to retry webhooks.** Failed deliveries now retry three times.") and names what else moved;
**Today** is the main thing next; **Blockers** what waits on someone. **Notes for questions**,
not spoken, has a line per ticket (where it stands, the time on it, the last update, what's
next) and the time split, for when someone asks. At the
client's meeting time (⚙ on the Standup card; `standup_cutoff`, 10:30, by default) the draft is
saved as that day's notes, unless a session saved better ones first, and the notes say Ledger wrote
them. Past notes are on the Standups page, and each new standup starts from the last one's Today.

**A better one from a session.** Ask a session for "today's standup": it calls `standup`, writes it
up with the tracker's titles and what changed in the code host, and saves it with `save_standup`
once you approve. Or have one do it every morning on its own: see
[scheduled sessions](scheduled-sessions.md).

## Days and cadence per client

Every client has a standup each weekday (`standup_weekdays`) unless you give it its own: a weekly
meeting on Mondays, every other Thursday, or none. Set it from the ⚙ on Today's Standup card, or:

```sh
ledger client standup NAME --days mon                                   # every Monday
ledger client standup NAME --days thu --every 2 --start 2026-01-08      # every other Thursday
ledger client standup NAME --days none                                  # no standup
ledger client standup NAME --default                                    # standup_weekdays
```

A daily standup covers the last working day; a weekly or every-other-week one covers everything
since the last meeting ("Since Mon Jan 5"). A client that doesn't work in tickets has no standup
unless you give it standup days.

[Back to the README](../README.md)
