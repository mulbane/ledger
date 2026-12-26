# Ledger

**A work ledger for your AI coding sessions.** Claude Code, Codex or any assistant that speaks MCP
record where each ticket stands, decisions to post, questions to take into your next conversation,
and time per ticket. You get a board with today's work, a standup ready to read out each morning,
and billable time, rounded fairly and ready for whatever time tracker you use.

It keeps **references, not content**: ticket ids, states and short next steps, never your code or
the ticket's details, which stay in your tracker. Your data stays on your own disk.

![Today](docs/screenshots/today.jpg)

## Get started

You need Docker, and Claude Code or Codex on the machine where you code (macOS or Linux; on
Windows, use WSL). Connecting also uses `curl` and `python3` 3.11+, which most machines have.

**1. Run it.** One container serves the board and the MCP server. Your data is one file,
`ledger.db`, kept in a folder you choose, where you can see it and back it up like any file:

```sh
mkdir -p ~/ledger
docker run -d --name ledger --restart unless-stopped -p 127.0.0.1:8000:8000 \
  -v ~/ledger:/data ghcr.io/mulbane/ledger
```

On Linux, also add `--user "$(id -u):$(id -g)"` so the container can write to your folder. With
[`compose.yaml`](compose.yaml): set `LEDGER_DATA=~/ledger` in `.env`, then `docker compose up -d`.

Times show in UTC until you set your time zone: add `-e LEDGER_TIMEZONE=Europe/Berlin` (yours) to
the command.

**2. Create your account.** Open <http://localhost:8000> and enter the one-time setup code from
the log:

```sh
docker logs ledger 2>&1 | grep -i "setup code"
```

**3. Connect your assistant.** The board then opens **Settings → Connect**: pick Claude Code or
Codex, and run the one command it shows in a terminal on the machine where you code. That connects
MCP (served by the same container at `/mcp`), stores a token and turns on time tracking (for Codex,
after you trust its hooks once with `/hooks`). It's safe to run again. Running Ledger on a
server instead, or connecting by hand? See [connecting](docs/connecting.md).

**4. Add a project.** On **Projects**, add one with the folder name of its repo (that's how
sessions are matched to it) and, if you work for more than one client, its client. Start a session in that repo and ask it for the brief. A client's own settings (its time tracker,
standups, tickets) open from **⚙ NAME settings** at the top of its pages.

**5. Day to day, ask your assistant.** Any session connected to Ledger can read and fix your time,
not only record it: "were the gaps on Tuesday really work?", "put Wednesday into Clockify", "bring
in what's already in our timesheet for March 2", "that hour after lunch was the mobile app, not
billing", "what's my total across clients this month?". It shows you
what it would change and asks before it does. More in
[asking your assistant](docs/time-tracking.md#asking-your-assistant).

To try it with made-up data first: `docker exec ledger ledger seed-demo`, then sign in as
`demo` / `demo`.

## What it does

- **Where each ticket stands.** Sessions hand off a ticket, its state and a short next step; the
  next session starts from there. An approved PR is suggested for merging, and a PR merged into
  another ticket's branch (a stack) waits on that ticket and is done when it is.
- **Decisions and questions** to post to your tracker or take into your next conversation, kept
  until you're done with them.
- **Standups** short enough to say out loud, ready on Today before the meeting: daily, weekly or
  every other week, per client. Notes are grouped by where work stands, and blockers come in
  full: who it waits on, since when, what unblocks it and the ask. See [standups](docs/standups.md).
- **An update when a session wraps up**, ready to paste into a chat: what that session did, what it
  changed on production, what's ready but not applied, and what's waiting. See
  [session updates](docs/session-updates.md).
- **The week** on one page, by client and project: hours, AI usage, which tickets were finished and
  the latest on the others. See [the week](docs/time-tracking.md#the-week).
- **Time per ticket** from session activity, rounded fairly, for whatever time tracker each client
  uses. Enter it by hand from the ready-made rows, or let a session do it. What was billed and what
  Ledger saw are both kept, and long stretches a session ran on its own with no prompt can be
  left for you to keep or drop (`unattended_minutes`). Rows whose prompts named other tickets
  than the branch's say so, or can take the prompts' ticket (`ticket_from_prompts`). Days not
  entered in the tracker yet, or changed since they were, can wait under Needs you until they
  are (`unentered_days`). See
  [time tracking](docs/time-tracking.md).
- **AI usage**: tokens and what they cost, per client, project and model, for any range of days, at
  API prices and as each one's share of what you pay for your subscription. See
  [AI usage](docs/tokens.md).
- **Time spent on a project** over its whole life, with work from before you used Ledger estimated
  from commit history (always marked as an estimate).
- **Several clients**, one at a time or all together, a client inside another (a product inside your
  company), clients that don't work in tickets, archiving. See [clients](docs/clients.md).

## Your data

Everything is one SQLite file, `ledger.db`, in the folder you mounted (`~/ledger` above):
stopping, removing or upgrading the container keeps it. Copy that folder and you've copied
everything.

**Rather let Docker keep it?** Use a volume instead of a folder: `-v ledger-data:/data` (and leave
`LEDGER_DATA` unset with Compose). Only `docker volume rm ledger-data` deletes it.

**Export** time as CSV or everything as JSON from Settings → Export, whenever you like.

**Backups:** `docker exec ledger ledger backup /data/backup-$(date +%F).db`, then copy it off the
machine with `docker cp`. Restoring, Postgres and MariaDB, and moving between them (`ledger db
move`) are in [storage and backups](docs/storage.md).

**No telemetry.** Ledger never phones home: no analytics, no update checks. The only outbound
connection it ever makes is to your own sign-in provider, if you set up single sign-on.

## Upgrading

1. Back up (above), and read the release notes for anything marked as a breaking change.
2. `docker pull ghcr.io/mulbane/ledger`, then remove the container and run the same command again.
   Your data stays, and Ledger updates its tables when it starts.

There's no going back to an older version after an upgrade except by restoring the backup. To
stay on one version, run a specific tag (`ghcr.io/mulbane/ledger:0.4.9`), or `:0` for the latest
0.x release; with Compose, set `LEDGER_VERSION`.

## More

- [Connecting](docs/connecting.md): the MCP address for each way of running Ledger, and setup by hand
- [Starting with your history](docs/backfill.md): past sessions' time and where tickets stood
- [AI usage](docs/tokens.md): where the counts come from, prices, your subscription
- [Troubleshooting](docs/troubleshooting.md): the setup code, Connect, the time hook, permissions
- [Clients](docs/clients.md): time trackers, a client inside another, clients without tickets, archiving
- [Session updates](docs/session-updates.md): what one session did, ready to paste
- [Scheduled sessions](docs/scheduled-sessions.md): a standup written each morning by the assistant you're signed in to
- [Configuration](docs/configuration.md): every setting and its default
- [Sign-in and security](docs/authentication.md): local accounts, OIDC, tokens, what's protected
- [Installing with pip](docs/install-pip.md), and [running on Kubernetes](docs/deploy-kubernetes.md)
- [The `ledger` command](docs/cli.md)

## Screenshots

All made-up data, from `ledger seed-demo`.

**A project:** decisions to post, questions to take in, each ticket's history, and the time spent
on it, with work from before tracking estimated from commit history.

![A project](docs/screenshots/project.jpg)

**A day's time:** a proposal from a session and possible time to settle first, then the day ready
to enter into the client's tracker (copy it, or let a session do it), and the time itself.

![Time](docs/screenshots/time.jpg)

**A client's time tracker,** set where it's used: where the time goes, the tracker's project
names, whether you or a session enters it, and how it rounds.

![Time tracker settings](docs/screenshots/tracker.jpg)

**A day already in the tracker:** what was billed first, Ledger's own record kept as evidence, and
time that wasn't billed folded away.

![A day copied from the tracker](docs/screenshots/copied.jpg)

**The week:** hours, AI usage and every ticket that moved, by client and project, with finished
tickets first.

![The week by client and project](docs/screenshots/week.jpg)

**A client inside another:** the week of a company that doesn't work in tickets, with a product
inside it (↳), and the client picker open: each page is about one client, so a screenshot names
no other.

![A client inside another](docs/screenshots/clients.jpg)

**Standups:** what the day was about, short enough to say out loud, with notes for when someone
asks. People are named by role; keep a people list and their names show next to it.

![Standups](docs/screenshots/standups.jpg)

**A session update:** what one session did, saved once you approve it and ready to copy into a chat.

![A session update](docs/screenshots/session-update.jpg)

**People** (optional, per client): who's who, their handles on each service, what they own, and
the questions waiting for them. Sessions suggest people as they meet them; you confirm each one.

![People](docs/screenshots/people.jpg)

**AI usage:** what each project used last month, at API prices and as its share of the
subscription.

![AI usage](docs/screenshots/tokens.jpg)

**Settings → Connect:** one command sets up Claude Code or Codex.

![Connect](docs/screenshots/connect.jpg)

**Settings → Sign-in:** single sign-on with your own provider, tested before it's switched on.

![Sign-in](docs/screenshots/sign-in.jpg)

## Questions and problems

Questions go in [Discussions](https://github.com/mulbane/ledger/discussions), problems in
[issues](https://github.com/mulbane/ledger/issues), and security problems privately: see
[SECURITY.md](SECURITY.md).

## License

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE). Contributions are welcome:
see [CONTRIBUTING.md](CONTRIBUTING.md).
