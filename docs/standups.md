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
next), grouped by where work stands (Merged, Waiting on review, Waiting on re-approval,
Waiting on another PR, Blocked, In progress), and the time split, for when someone asks. At the
client's meeting time (⚙ on the Standup card; `standup_cutoff`, 10:30, by default) the draft is
saved as that day's notes, unless a session saved better ones first, and the notes say Ledger wrote
them. Past notes are on the Standups page, and each new standup starts from the last one's Today.

**Blockers in full.** A blocker is what comes up in standup, so each one says what's blocked
and why, who it's waiting on (a role) and since when, what unblocks it, what's happening
meanwhile, and the ask:

> **Blocked: Billing export (ACME-57).** The export needs read access to the reporting
> database. Waiting on the platform lead since Tue 3:40 PM. Unblocks when the read-only role
> exists. Meanwhile the export runs against a copy. Ask: Can the role be created today?

A session gives these on the handoff that records the ticket `blocked` (`waiting_on`, `since`,
`unblocks_when`, `meanwhile`, `ask`), and they stay with the ticket while it's blocked. Who and
since when are always kept; the rest is prose, kept only if `free_text_allowed` includes
`blockers` (otherwise the session is told so, and the blocker says who and since when). Two
states say what a pull request waits on: `needs re-approval` (approved, changed since) and
`waiting on PR` (it goes up as soon as another one merges).

**People, if you want them.** Notes, handoffs and questions name people by role ("the platform
owner"), never by name. If you'd rather know who that is (and you won't always remember, months
later), keep a people list for the client: **⚙ NAME settings → People**, one person per line:

```
platform owner = Sam | slack: @sam | github: sam-k | note: owns the portal
team lead = Priya | linear: priya@example.com
```

Any service works (Slack, Linear, GitHub, email, whatever you use); the name, handles and note
are optional. Then choose what it's used for:

- **Show names next to roles**: the standup notes show "the platform owner (Sam)". Untick it
  before a screenshot.
- **Let sessions see this list**: the brief and `standup` include it, so a session can tell that
  `sam-k` reviewing your pull request is the platform owner. When it meets someone who isn't on
  the list, it asks you ("Is sam-k on GitHub the platform owner, Sam?") and suggests the entry
  (`propose_person`); it's added once you say yes (`confirm_person`, or **Yes, add it** under
  Needs you).

Everyone on the list is on the client's **People** page: name, role, handles, the note, when
they last came up in your standup notes, and the open questions waiting for them. What's stored
in notes and handoffs stays roles, so changing or clearing the list changes everything at once.
All of it is off, and empty, unless you set it.

**A better one from a session.** Ask a session for "today's standup": it calls `standup`, writes it
up with the tracker's titles and what changed in the code host, and saves it with `save_standup`
once you approve. Or have one do it every morning on its own: see
[scheduled sessions](scheduled-sessions.md).

**Session updates count.** If a session saved an [end-of-session update](session-updates.md) since
the last standup, `standup` includes it, with what changed on production, so the notes build on
what you already approved.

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
