# The `ledger` command

For installs with pip, or inside the container (`docker exec ledger ledger ...`).

```sh
ledger serve                  # the board and MCP at /mcp (migrates first)
ledger mcp --port 8001        # MCP alone, at http://localhost:8001/mcp
ledger migrate                # bring the schema up to date
ledger add <project> --client <client> --dirs <folder,folder> --priority 1
ledger configure <project> --priority 2 --status parked --rules "Never touch migrations."
ledger token new --name <what>    # ledger token list / ledger token revoke <n>
ledger user create <name>         # ledger user passwd <name> / ledger user list
ledger time 2026-01-15            # a day's billable time per client
ledger backup <path>
printf '%s' "$TOKEN" | ledger token adopt --name laptop   # keep an existing token as a named one
ledger export time --since 2026-01-01 --until 2026-01-31 -o time.csv   # billed time as CSV
ledger export all -o ledger.json        # every record as JSON (no passwords or tokens)
ledger db move --to <database URL>    # copy everything to another database (--force: replace)
ledger seed-demo                  # made-up demo data and a demo / demo user
ledger client archive <name>      # a client you stopped working for: off Today/Time, read-only, kept under Past clients
ledger client unarchive <name>    # bring it back (ledger client list shows both)
ledger client rename <old> <new>  # rename a client, with everything kept under its name
ledger client tracker <name> --name Harvest --where "Acme workspace"   # where its time goes
ledger client tracker <name> --round 6 --round-mode nearest --carry    # how its time rounds
ledger client tracker <name> --entry session   # a session enters its time ("hand": you do)
ledger client parent <name> <parent>   # part of another client: counted in its views too (leave <parent> out to undo)
ledger client standup <name> --days mon   # its own standup days ("none" for none, --default to undo)
                                  # --every 2 --start 2026-01-05: every other week from that meeting
ledger client remind <name> 21:00   # after this, sessions may offer an end-of-session update (--off: no)
ledger client tickets <name> --off   # a client without tickets: its time is by project
ledger spent <project>            # time spent over its life, by month (tracked and estimated)
git log --no-merges --author="you@example.com" --format=%aI | ledger estimate git <project>
                                  # estimate time before tracking began from commit times
ledger estimate clear <project>   # remove those estimates
```

Example Kubernetes manifests (placeholders only) are in [`deploy/kubernetes/`](../deploy/kubernetes/).

[Back to the README](../README.md)
