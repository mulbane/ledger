# Clients

Projects belong to clients: whoever the work is for, or your own company. With one client you
won't notice them; with several, every page is about one client: its name is at the top of the
sidebar, and the others appear only when you open that picker, so a page (or a screenshot of it)
never shows who else you work for. Today, Week, Time and AI usage can also show **All clients**
together, with a subtotal per client. Each client has its own address, `/c/NAME`, to bookmark.

Each client's settings open from **⚙ NAME settings** at the top of any page, and its time
tracker from **⚙** next to that on the Week and Time pages. Everything there can also be done
with `ledger client …` (see [the `ledger` command](cli.md)).

## Its time tracker

Where the client's time goes: Toggl, Harvest, Clockify, Jira Tempo, a company timesheet, or
nothing at all. Ledger never connects to the tracker or holds its login.

- **Name** and **where the time goes** (a workspace, an account or a URL, in the tracker's own words).
  Leave the name empty if this client's time isn't entered anywhere: its pages then just track time,
  even with an instance-wide `time_tracker` set.
- **Project names in the tracker**, only where they differ from Ledger's
  (`billing-api = Billing platform`), and how each entry's **description** reads
  (`{ticket} {title}` by default; `{note}` and `{project}` work too).
- **How time gets into it:** you enter it by hand (each day's Time page has it ready to copy, and a
  Mark as entered button), or a session enters it, through the browser (e.g. Claude in Chrome) or
  the tracker's API. See [entering time](time-tracking.md#entering-time-into-your-tracker).
- **Rounding:** the step (15 minutes by default), how it rounds, and whether leftovers carry
  through the week. See [rounding](time-tracking.md#rounding).

```sh
ledger client tracker "Acme Robotics" --name Harvest --where "Acme workspace" \
  --map "billing-api=Billing platform" --entry hand --round 15 --round-mode nearest
```

## Tickets from branch names

A ticket in a branch name (`feature/acme-42-retries` → ACME-42) counts as that ticket's time. For a
client that doesn't work in tickets (your own company, say), switch it off: its time is by
project whatever the branches are called, its week shows hours by project, Today lists each
project's next step, and it has no standup unless you give it standup days.
`ledger client tickets NAME --off`.

## A client inside another

A client can be part of another: a product that started inside your company, or one of several
engagements with the same consulting firm. It keeps its own chip (shown ↳ under its parent), Today,
week, time spent and standup, and its time also counts in the parent's views, with a subtotal per
client. One level only. Its time tracker stays its own: each client's own time is what goes into
its tracker. On the parent's Time page, its possible time can be kept or dropped there, and a
stretch marked not billable is not billable for both. `ledger client parent "Globex Labs" Globex`
(leave the parent out to undo).

## Standups

Each client can have its own standup days and cadence (every weekday, every Monday, every other
Thursday, or none), from the ⚙ on Today's Standup card. See [standups](standups.md).

## Renaming a client

A client is the name on its projects, in any capitals: a project given `acme robotics` joins
Acme Robotics as it's already spelled. To rename one, use `ledger client rename OLD NEW`: its
projects and everything kept under its name (entered days, standup notes and updates, its time
tracker and rounding, people, standup days, reminder, and links to its parent or sub-clients)
move together. It also joins a client split in two by a capital (from before 0.4.23):
`ledger client rename acme Acme`. If both spellings have something for the same day, say a day
entered under each, nothing changes and it says which: remove one, then rename.

## Archiving a client

Stopped working for one? Archive it from its settings (or `ledger client archive NAME`): it leaves
the client picker, Today and Time, its projects become read-only, and its history stays under Past clients
on the Projects page, where you can export it or bring it back.

[Back to the README](../README.md)
