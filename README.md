# Ledger

**A work ledger for your AI coding sessions.** Claude Code, Codex or any assistant that speaks MCP
record where each ticket stands, decisions to post, questions to take into your next conversation,
and time per ticket. You get a board with today's work, a standup ready to read out each morning,
and billable time in 15-minute steps.

It keeps **references, not content**: ticket ids, states and short next steps, never your code or
the ticket's details, which stay in your tracker. Your data stays on your own disk.

![Today](docs/screenshots/today.jpg)

## Get started

You need Docker, and Claude Code or Codex on the machine where you code (macOS or Linux; on
Windows, use WSL). Connecting also uses `curl` and `python3` 3.11+, which most machines have.

**1. Run it.** One container serves the board and the MCP server; your data goes in a volume
(or use [`compose.yaml`](compose.yaml): `docker compose up -d`):

```sh
docker run -d --name ledger --restart unless-stopped -p 127.0.0.1:8000:8000 \
  -v ledger-data:/data ghcr.io/mulbane/ledger
```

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
sessions are matched to it) and, if you work for more than one client, its client. Start a session in that repo and ask it for the brief.

To try it with made-up data first: `docker exec ledger ledger seed-demo`, then sign in as
`demo` / `demo`.

## What it does

- **Where each ticket stands.** Sessions hand off a ticket, its state and a short next step; the next
  session starts from there.
- **Decisions and questions.** Decisions to post to your tracker, and questions to take into your next
  conversation, are kept until you're done with them.
- **Standups.** A short draft each weekday from what moved and where the time went, ready before your
  standup. See [standups](docs/standups.md).
- **Time per ticket** from session activity, rounded fairly to billable steps (the day's total, not each entry), with corrections and meetings,
  for whatever time tracker each client uses. See [time tracking](docs/time-tracking.md).
- **Time spent on a project** over its whole life, month by month, as a page and a CSV, with work
  from before you used Ledger estimated from commit history and always marked as an estimate.
- **Several clients.** Projects belong to clients, and every page shows one client at a time, or all of them together on Today, Time and the week, with a subtotal per client. A client can be part of another (a product inside your company, an engagement inside a consulting firm), counted in both, and each client has its own standup days. A client that doesn't work in tickets (your own company, say) gets its time by project and no standup. Archive a client you've stopped working for, and its history stays exportable.

## Your data

Everything is one SQLite file, `ledger.db`. With the command above it's in a Docker volume,
`ledger-data`: stopping, removing or upgrading the container keeps it, and only
`docker volume rm ledger-data` deletes it.

**To keep it in a folder you choose** instead, where you can see it and back it up like any file,
mount that folder:

```sh
mkdir -p ~/ledger
docker run -d --name ledger --restart unless-stopped -p 127.0.0.1:8000:8000 \
  -v ~/ledger:/data ghcr.io/mulbane/ledger
```

On a Mac or Windows that's all. On Linux, also add `--user "$(id -u):$(id -g)"` so the container
can write to your folder.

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
stay on one version, run a specific tag (`ghcr.io/mulbane/ledger:0.1.0`), or `:0` for the latest
0.x release; with Compose, set `LEDGER_VERSION`.

## More

- [Connecting](docs/connecting.md): the MCP address for each way of running Ledger, and setup by hand
- [Starting with your history](docs/backfill.md): past sessions' time and where tickets stood
- [Troubleshooting](docs/troubleshooting.md): the setup code, Connect, the time hook, permissions
- [Scheduled sessions](docs/scheduled-sessions.md): standups and a weekly time check, run on a schedule by the assistant you're signed in to
- [Configuration](docs/configuration.md): every setting and its default
- [Sign-in and security](docs/authentication.md): local accounts, OIDC, tokens, what's protected
- [Installing with pip](docs/install-pip.md), and [running on Kubernetes](docs/deploy-kubernetes.md)
- [The `ledger` command](docs/cli.md)

## Screenshots

All made-up data, from `ledger seed-demo`.

**A project:** decisions to post, questions to take in and the answers you got, and each
ticket's history.

![A project](docs/screenshots/project.jpg)

**A day's time:** in 15-minute steps, with a meeting entered by hand, time on a branch without a
ticket, a proposal from a session, and possible time to keep or drop.

![Time](docs/screenshots/time.jpg)

**The week:** each day, each ticket, the total, and a CSV for your time tracker.

![The week](docs/screenshots/week.jpg)

**Standups:** short enough to say out loud.

![Standups](docs/screenshots/standups.jpg)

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
