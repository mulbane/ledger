# Session updates

A short text to paste into a team chat when a session wraps up: what that one session did and where
things stand. Not a day's or a client's roll-up; that's the [standup](standups.md).

```
Billing update: the new API client is in review

Done:
ACME-42: billing now talks to the new API through one client, so the old one can go (billing-api, PR #128).

Changed on production:
Dropped the legacy pricing table. It had no reads in 30 days, so nobody should notice.

Ready but not applied:
The switch to the new API sits behind a flag, waiting on an OK from the tech lead.

Waiting:
ACME-51, invoice rounding: the finance lead picks between the customer's currency and two decimals.
```

**Ask for it.** Tell the session you're wrapping up and want an update. It calls `session_update`,
which returns what Ledger has for that session: where it worked, its tickets and what it said about
them, changes, decisions, and questions. It writes the text from that and from what it knows it did,
shows it to you, and saves it with `save_session_update` once you approve. A part with nothing in it
is left out.

**Where it's kept.** On Today, and on that day when you look back (← on Today), with a Copy button.
Saving again the same day replaces it. The next standup includes it. A session left open for days
gets a new update each day, covering what's new since its last one. One that worked for two clients
writes one for each.

**Names.** It's stored with roles ("the tech lead"). If the client's
[people list](standups.md) shows names, the text you copy has them too.

## Changes, as they happen

So the update doesn't depend on memory, a session records two things the moment they happen, with
`record_change`:

- `production`: it changed something there, and whether that affects anyone's work.
- `ready`: it prepared a change that waits for a go-ahead, and whose.

A change that's ready stays in the project's brief until `settle_change` says it was applied (it's a
production change from then on) or won't be. Recording one is never permission to make it.

## Which session is which

A session passes its own id (`session`) when it records something. In Claude Code that's
`$CLAUDE_CODE_SESSION_ID`, the same id the time hook sends. Without it, Ledger fills it in only when
exactly one session is in the middle of a reply on that project. With two at once it's left blank,
and those handoffs come back marked as having no session, for the session to say whether they're its
own. Anything recorded before 0.4.1 has no session either.

## A reminder

Off unless you set it, per client: **⚙** on Today's Standup card, or

```sh
ledger client remind NAME 21:00     # --off for none
```

When a session records a handoff after that time (and up to eight hours later), and hasn't saved an
update since, it's told it can offer you one.

[Back to the README](../README.md)
