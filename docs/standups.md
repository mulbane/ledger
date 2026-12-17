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

**Names, if you want them.** Notes, handoffs and questions name people by role ("the platform
owner"), never by name. If you'd rather see who that is, keep a people list for the client
(**⚙ NAME settings → People**, one `role = name` per line) and tick **Show names next to roles**:
the standup notes on the board, and what `standup` gives a session, show "the platform owner
(Sam)". What's stored stays roles, so changing or clearing the list changes every note at once.
It's off, and empty, unless you set it; untick it before taking a screenshot.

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
