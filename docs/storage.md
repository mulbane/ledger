# Storage and backups

Where your data lives, how to back it up, and how to move it to another database.

Ledger works with SQLite (the default), Postgres and MariaDB 11:

| Database | `LEDGER_DATABASE_URL` | With pip |
| --- | --- | --- |
| SQLite | `sqlite:////data/ledger.db` | nothing more |
| Postgres | `postgresql+psycopg://ledger:<password>@<host>:5432/ledger` | `ledger[postgres]` |
| MariaDB | `mysql+pymysql://ledger:<password>@<host>:3306/ledger` | `ledger[mariadb]` |

The Docker image has both drivers; with pip, e.g.
`pip install "ledger[mariadb] @ git+https://github.com/mulbane/ledger"`. Ledger creates and updates
its tables itself; on Postgres and MariaDB, create the empty database and its user first.

## SQLite

By default your data is one SQLite file on your disk:

- **pip:** `./ledger.db` in the directory you run `ledger serve` from (set `LEDGER_DATABASE_URL`,
  e.g. `sqlite:////home/me/.local/share/ledger/ledger.db`, to put it elsewhere).
- **Docker:** `/data/ledger.db`, in the folder you mount at `/data` (`-v ~/ledger:/data`, as in the
  README; with Compose, `LEDGER_DATA=~/ledger`), or in the `ledger-data` volume if you mount that. On Linux, a folder needs `--user "$(id -u):$(id -g)"` on `docker run`, or
  `sudo chown 10001 ~/ledger` (the image's own user). If Ledger can't write there it stops and says
  which.

## Export

Your data out, any time, in plain formats:

- **Time as CSV:** what's billed, one row per stretch (date, start, end, minutes, hours, client,
  project, ticket, title, note, whether it was entered by hand, and whether the day is marked
  entered). From the Week page (**Download CSV**), from Settings → Export for any range, or
  `docker exec ledger ledger export time --since 2026-01-01 --until 2026-01-31 > time.csv`.
- **Everything as JSON:** every project, ticket, handoff, decision, question, standup, time entry
  and activity event, times in UTC. From Settings → Export, or
  `docker exec ledger ledger export all > ledger.json`. Users, passwords, tokens and instance
  secrets are never included.

## Backups and restore

**Back up** with `ledger backup <path>`: a consistent copy of the SQLite file, safe while Ledger
runs. Give each one its own name (it won't overwrite), then copy it somewhere else, since a backup
in the same volume goes if the volume goes:

```sh
docker exec ledger ledger backup /data/backup-$(date +%F).db
docker cp ledger:/data/backup-$(date +%F).db ~/ledger-backups/
```

With a folder mounted at `/data`, the backup is already a file in that folder. On Postgres and
MariaDB, `ledger backup` prints the `pg_dump` or `mariadb-dump` command to use instead.

**Restore** a SQLite backup by putting it back as `ledger.db` while Ledger is stopped:

```sh
docker stop ledger
docker cp ~/ledger-backups/backup-2026-01-15.db ledger:/data/ledger.db
docker start ledger
```

(With a folder mounted at `/data`, copy the file over `ledger.db` in that folder instead.)
On Postgres and MariaDB, restore with `pg_restore` or `mariadb`, then start Ledger.

## Postgres or MariaDB

**Choose one** when more than one Ledger process shares the data (more than one replica, or the
board and `ledger mcp` running separately on different machines), or when you already back up
such a server. [`compose.yaml`](../compose.yaml) has a profile for each. Put the settings in a
file named `.env` next to `compose.yaml`; Compose reads it on every command, so a later
`docker compose up -d` stays on the same database instead of starting an empty SQLite board:

```sh
COMPOSE_PROFILES=postgres
LEDGER_DB_PASSWORD=<a long random password, letters and digits only>
LEDGER_DATABASE_URL=postgresql+psycopg://ledger:<the same password>@postgres:5432/ledger
```

For MariaDB, `COMPOSE_PROFILES=mariadb` and
`LEDGER_DATABASE_URL=mysql+pymysql://ledger:<the same password>@mariadb:3306/ledger`. Then
`docker compose up -d`. The password in the URL must equal `LEDGER_DB_PASSWORD`: the database
container is created with it.

## Moving to another database

`ledger db move --to <url>` copies everything to another database, in any direction between the
three. It brings the target's schema up to date, copies every table, checks that each one has the
same number of rows on both sides, and prints the `LEDGER_DATABASE_URL` to switch to. The current
database is only read, so going back is just not switching. The target must be empty; `--force`
replaces what it holds.

With Docker, for example from SQLite to MariaDB:

```sh
docker exec ledger ledger db move --to "mysql+pymysql://ledger:<password>@<host>:3306/ledger"
```

then run the container again with `-e LEDGER_DATABASE_URL=<that URL>` (with Compose, set it in
`.env` as above). Anything recorded while the move runs isn't copied, and the row counts will say
so: move when no session is recording, or run it again with `--force`.

[Back to the README](../README.md)
