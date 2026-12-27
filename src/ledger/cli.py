"""The `ledger` command."""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import typer

app = typer.Typer(no_args_is_help=True, help="Ledger: a work ledger for your AI coding sessions.")


def _version(value: bool):
    if value:
        from . import __version__

        typer.echo(__version__)
        raise typer.Exit()


@app.callback()
def _main(
    version: bool = typer.Option(
        False, "--version", callback=_version, is_eager=True, help="Show the version and exit."
    ),
):
    """Ledger: a work ledger for your AI coding sessions."""


token_app = typer.Typer(no_args_is_help=True, help="API tokens for MCP and the activity hook.")
app.add_typer(token_app, name="token")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("alembic.runtime.plugins").setLevel(logging.WARNING)
user_app = typer.Typer(no_args_is_help=True, help="People who sign in to the board (local auth).")
app.add_typer(user_app, name="user")
client_app = typer.Typer(
    no_args_is_help=True, help="Clients: archive one you've stopped working for."
)
app.add_typer(client_app, name="client")
estimate_app = typer.Typer(
    no_args_is_help=True,
    help="Time before tracking began, estimated from commit history (never billed).",
)
app.add_typer(estimate_app, name="estimate")
db_app = typer.Typer(no_args_is_help=True, help="The database itself.")
app.add_typer(db_app, name="db")


def _fail(message: str) -> None:
    typer.echo(message, err=True)
    raise typer.Exit(1)


@app.command()
def migrate():
    """Bring the database schema up to date."""
    from .db import migrate as run

    run()
    typer.echo("database is up to date")


@app.command()
def serve(
    host: str = typer.Option(None, help="Default: the host setting (127.0.0.1)"),
    port: int = typer.Option(None, help="Default: the port setting (8000)"),
    mcp: bool = typer.Option(None, "--mcp/--no-mcp", help="Serve MCP at /mcp too"),
):
    """Run the board (and, by default, MCP at /mcp) in one process."""
    import uvicorn

    from . import users
    from .asgi import create_app
    from .config import settings
    from .db import check_writable, session
    from .db import migrate as run_migrations
    from .web import auth

    s = settings()
    bind = host or s.host
    # The database first: a fresh install has no tables until migrations run, and the sign-in
    # mode (checked next) reads its settings from there.
    check_writable(s.database_url)
    if s.auto_migrate:
        run_migrations()
    auth.check_bind(bind)
    if auth.mode() == "local":
        with session() as db:
            users.announce(db)
    uvicorn.run(
        create_app(mcp),
        host=bind,
        port=port or s.port,
        proxy_headers=True,
        forwarded_allow_ips=s.trusted_proxies,
    )


@app.command()
def mcp(
    host: str = typer.Option(None, help="Default: the host setting"),
    port: int = typer.Option(8001, help="Port for MCP alone"),
):
    """Run only the MCP server over HTTP (bearer token), at /mcp."""
    import uvicorn

    from .config import settings
    from .db import migrate as run_migrations
    from .mcpserver import http_app

    if settings().auto_migrate:
        run_migrations()
    uvicorn.run(http_app(), host=host or settings().host, port=port)


@app.command()
def add(
    project: str,
    client: str = typer.Option("", help="Who the work is for"),
    dirs: str = typer.Option("", help="Comma-separated repo folder names"),
    priority: int = typer.Option(3, help="1 (highest) to 5"),
    next_step: str = typer.Option("", help="The first next step"),
):
    """Add a project."""
    from . import service
    from .db import session

    try:
        with session() as db:
            p = service.add_project(
                db,
                project,
                client=client or None,
                dirs=[d.strip() for d in dirs.split(",") if d.strip()],
                priority=priority,
                next_step=next_step or None,
            )
            typer.echo(f"added {p.name}" + (f" for {p.client}" if p.client else ""))
    except service.WriteRefused as e:
        _fail(str(e))


@app.command()
def configure(
    project: str,
    client: str = typer.Option(None, help="Who the work is for"),
    dirs: str = typer.Option(None, help="Comma-separated repo folder names"),
    priority: int = typer.Option(None, help="1 (highest) to 5"),
    status: str = typer.Option(None, help="active or parked"),
    next_step: str = typer.Option(None, help="The project's next step"),
    rules: str = typer.Option(None, help="Standing rules shown to sessions in the brief"),
):
    """Change a project's settings. Pass "" to clear one."""
    from . import service
    from .db import session

    fields: dict = {}
    if client is not None:
        fields["client"] = client.strip() or None
    if dirs is not None:
        fields["dirs"] = [d.strip() for d in dirs.split(",") if d.strip()] or None
    if priority is not None:
        fields["priority"] = priority
    if status is not None:
        fields["status"] = status
    if next_step is not None:
        fields["next_step"] = next_step.strip() or None
    if rules is not None:
        fields["rules"] = rules.strip() or None
    try:
        with session() as db:
            p = service.update_project(db, project, source="cli", **fields)
            typer.echo(
                f"{p.name}: client={p.client!r} dirs={p.dirs!r} priority={p.priority} "
                f"status={p.status} next_step={p.next_step!r} rules={p.rules!r}"
            )
    except (service.WriteRefused, LookupError) as e:
        _fail(str(e))


@estimate_app.command("git")
def estimate_git(
    project: str,
    before: str = typer.Option("", help="Only before this day (default: when tracking began)"),
    gap: int = typer.Option(120, help="Commits less than this many minutes apart are one stretch"),
    lead: int = typer.Option(30, help="Minutes of work counted before a stretch's first commit"),
):
    """Estimate time worked before tracking began from commit times, one ISO time per line on
    standard input. Replaces this project's earlier git estimate. Only your own commits:

    git log --all --no-merges --author="you@example.com" --format=%aI | ledger estimate git NAME
    """
    import sys
    from datetime import date, datetime, time
    from zoneinfo import ZoneInfo

    from . import service, spent
    from .config import settings
    from .db import session

    times = []
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            times.append(datetime.fromisoformat(line.replace("Z", "+00:00")))
        except ValueError:
            _fail(f"Not an ISO time: {line[:40]!r}. Use git log --format=%aI.")
    cutoff = None
    if before:
        try:
            cutoff = datetime.combine(
                date.fromisoformat(before), time(), tzinfo=ZoneInfo(settings().timezone)
            )
        except ValueError:
            _fail("--before takes a day, YYYY-MM-DD.")
    try:
        with session() as db:
            r = spent.estimate_from_git(
                db, project, times, before=cutoff, gap_minutes=gap, lead_minutes=lead
            )
    except (LookupError, service.WriteRefused) as e:
        _fail(str(e))
    typer.echo(
        f"{r['project']}: {r['commits']} commits before {r['before']:%Y-%m-%d} make "
        f"{r['stretches']} stretches, about {r['hours']} hours (estimated, never billed)."
    )


@estimate_app.command("clear")
def estimate_clear(project: str):
    """Remove a project's estimates."""
    from . import service, spent
    from .db import session

    try:
        with session() as db:
            n = spent.clear_estimates(db, project)
    except (LookupError, service.WriteRefused) as e:
        _fail(str(e))
    typer.echo(f"Removed {n} estimated stretches.")


@app.command("spent")
def spent_cmd(project: str):
    """Time spent on a project over its life: tracked hours by month, and estimates from commit
    history before tracking began, shown apart."""
    from . import spent
    from .db import session

    try:
        with session() as db:
            s = spent.summary(db, project)
    except LookupError as e:
        _fail(str(e))
    typer.echo(f"{s['project']}: {s['tracked']}h tracked, {s['estimated']}h estimated from git")
    if s["first"]:
        typer.echo(f"worked {s['first']} to {s['last']}; tracking began {s['tracking_began']}")
    for m in s["months"]:
        est = f"  + {m['estimated']}h estimated" if m["estimated"] else ""
        typer.echo(f"  {m['label']:9} {m['tracked']:6}h tracked{est}")


@client_app.command("parent")
def client_parent(
    name: str,
    parent: str = typer.Argument("", help="The client it's part of; leave out to undo"),
):
    """Make a client part of another: it keeps its own chip, time and standup, and its time also
    counts in the parent's views, with a subtotal per client. Leave PARENT out to undo."""
    from . import service
    from .db import session

    try:
        with session() as db:
            done = service.set_parent(db, name, parent or None, source="cli")
    except service.WriteRefused as e:
        _fail(str(e))
    typer.echo(f"{done} is part of {parent}." if parent else f"{done} is on its own.")


@client_app.command("standup")
def client_standup(
    name: str,
    days: str = typer.Option("", help='e.g. "mon" or "mon,wed,fri"; "none" for no standup'),
    default: bool = typer.Option(False, "--default", help="Back to the instance's days"),
    every: int = typer.Option(1, help="1: every week; 2: every other week"),
    start: str = typer.Option("", help="Every other week: the date of one meeting, YYYY-MM-DD"),
    time: str = typer.Option("", help="When the meeting starts, HH:MM (default standup_cutoff)"),
):
    """A client's standup cadence, when it differs from `standup_weekdays`: which days, every
    week or every other week (counted from one meeting's date)."""
    from datetime import date as _date

    from . import service
    from .db import session

    if not days and not default:
        _fail('Pass --days "mon,thu" (or "none"), or --default.')
    chosen = None if default else ([] if days.strip().lower() == "none" else days.split(","))
    try:
        with session() as db:
            done = service.set_standup_days(
                db,
                name,
                chosen,
                source="cli",
                every=every,
                start=_date.fromisoformat(start) if start else None,
                time=time or None,
            )
    except service.WriteRefused as e:
        _fail(str(e))
    said = "the default days" if chosen is None else (", ".join(chosen) or "no standup")
    if chosen and every == 2:
        said += f", every other week from {start}"
    typer.echo(f"{done}: {said}.")


@client_app.command("remind")
def client_remind(
    name: str,
    at: str = typer.Argument("", help="HH:MM, e.g. 21:00"),
    off: bool = typer.Option(False, "--off", help="No reminder"),
):
    """After this time, tell the client's sessions they can offer an end-of-session update."""
    from . import service, sessions
    from .db import session

    if bool(at.strip()) == off:
        _fail("Pass a time (21:00), or --off.")
    try:
        with session() as db:
            done, when = sessions.set_reminder(db, name, "" if off else at, source="cli")
    except service.WriteRefused as e:
        _fail(str(e))
    typer.echo(f"{done}: " + (f"sessions are reminded after {when}." if when else "no reminder."))


@client_app.command("tickets")
def client_tickets(name: str, off: bool = typer.Option(False, "--off", help="Switch it off")):
    """Whether a ticket in a branch name (feature/abc-42-…) counts for this client. --off for a
    client that doesn't work in tickets: its time is by project."""
    from . import service
    from .db import session

    try:
        with session() as db:
            done, changed = service.set_branch_tickets(db, name, not off, source="cli")
    except service.WriteRefused as e:
        _fail(str(e))
    state = "off" if off else "on"
    extra = f" ({changed} past events now plain project time)" if changed else ""
    typer.echo(f"Tickets from branch names are {state} for {done}{extra}.")


@client_app.command("archive")
def client_archive(name: str):
    """Archive a client you've stopped working for: out of the client picker, Today and Time; its
    projects read-only; its history kept (Past clients on the Projects page)."""
    from . import service
    from .db import session

    try:
        with session() as db:
            done = service.archive_client(db, name, source="cli")
    except service.WriteRefused as e:
        _fail(str(e))
    typer.echo(f'{done} archived. Export it with `ledger export all --client "{done}"`.')


@client_app.command("unarchive")
def client_unarchive(name: str):
    """Bring an archived client back."""
    from . import service
    from .db import session

    try:
        with session() as db:
            done = service.unarchive_client(db, name, source="cli")
    except service.WriteRefused as e:
        _fail(str(e))
    typer.echo(f"{done} is back.")


@client_app.command("tracker")
def client_tracker(
    name: str,
    tracker_name: str = typer.Option(None, "--name", help="The tracker, e.g. Harvest"),
    where: str = typer.Option(None, help="Where the time goes: its workspace, account or URL"),
    description: str = typer.Option(None, help='How entries read, e.g. "{ticket} {title}"'),
    map_: list[str] = typer.Option(None, "--map", help='"ledger project=tracker project"'),
    round_minutes: int = typer.Option(
        None, "--round", help="Round to this many minutes (0: default)"
    ),
    round_mode: str = typer.Option(None, "--round-mode", help="nearest, up, down or each"),
    entry: str = typer.Option(None, help='How time gets into it: "hand" or "session"'),
    carry: bool = typer.Option(
        None, "--carry/--no-carry", help="Carry rounding leftovers to the next day of the week"
    ),
):
    """Where a client's time goes: any time tracker, and how its time rounds. Without options,
    shows it."""
    from . import service, tracker
    from .db import session

    try:
        with session() as db:
            client = service.client_name(db, name)
            if (
                any(x is not None for x in (tracker_name, where, description))
                or map_
                or round_minutes is not None
                or round_mode is not None
                or carry is not None
                or entry is not None
            ):
                tracker.save(
                    db,
                    client,
                    name=tracker_name,
                    where=where,
                    description=description,
                    projects=tracker.parse_mapping(",".join(map_)) if map_ else None,
                    round_minutes=round_minutes,
                    round_mode=round_mode,
                    round_carry=carry,
                    entry=entry,
                )
            t = tracker.get(db, client)
    except (service.WriteRefused, LookupError) as e:
        _fail(str(e))
    typer.echo(
        f"{client}: {t['name'] or '(no tracker)'}" + (f" · {t['where']}" if t["where"] else "")
    )
    typer.echo(f"  description: {t['description']}")
    typer.echo(f"  entered: {'by a session' if t['entry'] == 'session' else 'by hand'}")
    carried = ", leftovers carried through the week" if t["round_carry"] else ""
    typer.echo(f"  rounding: {t['round_minutes']} minutes, {t['round_mode']}{carried}")
    for k, v in t["projects"].items():
        typer.echo(f"  {k} = {v}")


@client_app.command("rename")
def client_rename(old: str, new: str):
    """Rename a client: its projects and everything kept under its name (entered days, standup
    notes, its tracker, people, schedule, reminder, parent link) move together. Also joins a
    client split by a capital: `ledger client rename acme Acme`."""
    from . import service
    from .db import session

    try:
        with session() as db:
            was, now = service.rename_client(db, old, new, source="cli")
    except service.WriteRefused as e:
        _fail(str(e))
    typer.echo(f"{was} is now {now}.")


@client_app.command("list")
def client_list():
    """Clients, and which are archived."""
    from . import service
    from .db import session

    with session() as db:
        active = sorted({p.client for p in service.projects(db) if p.client})
        past = service.archived_client_names(db)
    for c in active:
        typer.echo(c)
    for c in past:
        typer.echo(f"{c} (archived)")


@token_app.command("new")
def token_new(name: str = typer.Option("default", help="What the token is for")):
    """Make an API token. It's printed once; only its hash is stored."""
    from . import tokens
    from .db import session

    with session() as db:
        row, token = tokens.new(db, name)
        tid = row.id
    typer.echo(token)
    typer.echo(f"token #{tid} ({name}). Shown once: store it now.", err=True)


@token_app.command("adopt")
def token_adopt(name: str = typer.Option(..., help="What the token is for")):
    """Keep an existing token as a named one, revocable on the board: reads the token from
    standard input, stores only its hash. E.g. the one set by LEDGER_API_TOKEN, before you
    remove it from the environment."""
    import sys

    from . import tokens
    from .db import session

    token = sys.stdin.readline().strip()
    try:
        with session() as db:
            row = tokens.adopt(db, token, name)
            db.flush()
            tid = row.id
    except ValueError as e:
        _fail(str(e))
    typer.echo(f"token #{tid} ({name}) stored; the token itself is unchanged")


@token_app.command("list")
def token_list():
    """List API tokens (never the tokens themselves)."""
    from . import tokens
    from .db import session

    with session() as db:
        for t in tokens.listing(db):
            state = f"revoked {t.revoked_at:%Y-%m-%d}" if t.revoked_at else "active"
            used = f"{t.last_used_at:%Y-%m-%d %H:%M}" if t.last_used_at else "never"
            typer.echo(f"#{t.id}  {tokens.shown(t.prefix)}…  {t.name}  {state}  last used {used}")


@token_app.command("revoke")
def token_revoke(token_id: int):
    """Revoke an API token by its number."""
    from . import tokens
    from .db import session

    try:
        with session() as db:
            tokens.revoke(db, token_id)
    except LookupError as e:
        _fail(str(e))
    typer.echo(f"token #{token_id} revoked")


def _password(confirm: bool = True, from_stdin: bool = False) -> str:
    # e.g. printf '%s' "$PW" | docker exec -i ledger ledger user create bob --password-stdin
    if from_stdin:
        import sys

        return sys.stdin.readline().rstrip("\n")
    return typer.prompt("Password", hide_input=True, confirmation_prompt=confirm)


@user_app.command("create")
def user_create(
    name: str,
    password_stdin: bool = typer.Option(
        False, "--password-stdin", help="Read the password from standard input (no prompt)"
    ),
):
    """Add a user who can sign in to the board. Prompts for the password, or reads it from
    standard input with --password-stdin."""
    from . import users
    from .db import session

    password = _password(from_stdin=password_stdin)
    try:
        with session() as db:
            users.create(db, name, password)
    except users.Refused as e:
        _fail(str(e))
    typer.echo(f"user {name} created")


@user_app.command("passwd")
def user_passwd(name: str):
    """Change a user's password (signs out their sessions). Prompts for the new password."""
    from . import users
    from .db import session

    password = _password()
    try:
        with session() as db:
            users.set_password(db, name, password)
    except users.Refused as e:
        _fail(str(e))
    typer.echo(f"password changed for {name}")


@user_app.command("list")
def user_list():
    """List users (never their passwords)."""
    from sqlalchemy import select

    from .db import session
    from .models import User

    with session() as db:
        for u in db.scalars(select(User).order_by(User.id)):
            last = f"{u.last_login_at:%Y-%m-%d %H:%M}" if u.last_login_at else "never"
            typer.echo(f"{u.username}  last sign-in {last}")


@app.command()
def backup(path: str):
    """Copy the database to PATH (SQLite online backup). Otherwise prints the dump command."""
    import sqlite3
    from pathlib import Path

    from sqlalchemy.engine import make_url

    from .config import settings

    url = make_url(settings().database_url)
    if url.get_backend_name() in ("mysql", "mariadb"):
        typer.echo(
            "This instance uses MariaDB: back it up with mariadb-dump, for example\n"
            "  mariadb-dump --single-transaction -h <host> -u <user> -p <database> > ledger.sql\n"
            "(the same connection details as LEDGER_DATABASE_URL)."
        )
        raise typer.Exit(0)
    if url.get_backend_name() != "sqlite":
        typer.echo(
            "This instance uses Postgres: back it up with pg_dump, for example\n"
            '  pg_dump --format=custom --file ledger.dump "$DATABASE_URL"\n'
            "(use the same connection details as LEDGER_DATABASE_URL, without the "
            "+psycopg driver suffix)."
        )
        raise typer.Exit(0)
    source = Path(url.database or "").expanduser()
    if not source.exists():
        _fail(f"No database file at {source}.")
    target = Path(path).expanduser()
    if target.exists():
        _fail(f"{target} already exists; pick a new path.")
    src = sqlite3.connect(str(source))
    dst = sqlite3.connect(str(target))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    typer.echo(f"backed up {source} to {target}")


@db_app.command("move")
def db_move(
    to: str = typer.Option(..., "--to", help="The database URL to copy everything to"),
    force: bool = typer.Option(False, help="Replace whatever the target already holds"),
):
    """Copy everything to another database (SQLite, Postgres or MariaDB). The current one is
    only read, so going back is just not switching."""
    from sqlalchemy.exc import ArgumentError, DBAPIError

    from . import move
    from .config import settings

    target = move.masked(to)
    typer.echo(f"moving to {target}")
    try:
        counts = move.move(settings().database_url, to, force=force, say=typer.echo)
    except move.Refused as e:
        _fail(str(e))
    except ImportError as e:
        _fail(f"{e}: install the driver, e.g. pip install 'ledger[postgres,mariadb]'.")
    except (ArgumentError, DBAPIError) as e:
        _fail(f"The move stopped: {getattr(e, 'orig', None) or e}")
    width = max(len(name) for name in counts)
    differ = [name for name, (a, b) in counts.items() if a != b]
    for name, (a, b) in counts.items():
        typer.echo(f"  {name:<{width}}  {a:>7} → {b:<7} {'DIFFERS' if name in differ else 'ok'}")
    if differ:
        _fail(
            "Row counts differ (was Ledger writing during the move?). Nothing was switched; "
            "run it again with --force."
        )
    typer.echo(
        f"Every table matches. To switch, restart Ledger with\n  LEDGER_DATABASE_URL={target}"
    )
    if "***" in target:
        typer.echo("(with the real password in place of ***)")


@app.command("seed-demo")
def seed_demo(
    force: bool = typer.Option(False, help="Seed even if the database already has projects"),
):
    """Fill the database with made-up companies, projects, tickets and time (for screenshots)."""
    from . import demo
    from .db import session

    with session() as db:
        try:
            out = demo.seed(db, force=force)
        except demo.NotEmpty as e:
            _fail(str(e))
    typer.echo(out)


@app.command("export")
def export_cmd(
    what: str = typer.Argument(..., help="time (CSV) or all (JSON)"),
    since: str = typer.Option("", help="time: first day, YYYY-MM-DD (default: 30 days ago)"),
    until: str = typer.Option("", help="time: last day, YYYY-MM-DD (default: today)"),
    client: str = typer.Option("", help="One client (default: every client)"),
    output: str = typer.Option("", "--output", "-o", help="A file (default: print it)"),
):
    """Your data out: billed time as CSV, or every record as JSON (no passwords or tokens)."""
    import json

    from . import export, service
    from .config import settings
    from .db import session

    tz = ZoneInfo(settings().timezone)
    today = datetime.now(tz).date()
    try:
        start = date.fromisoformat(since) if since else today - timedelta(days=30)
        end = date.fromisoformat(until) if until else today
    except ValueError:
        _fail("Dates must be YYYY-MM-DD.")
    with session() as db:
        try:
            if what == "time":
                text = export.time_csv(db, client or None, start, end)
            elif what == "all":
                text = json.dumps(export.everything(db, client=client or None), indent=1) + "\n"
            else:
                _fail("Export `time` (CSV) or `all` (JSON).")
        except service.WriteRefused as e:
            _fail(str(e))
    if output:
        with open(output, "w", encoding="utf-8") as f:
            f.write(text)
        typer.echo(f"written to {output}")
    else:
        typer.echo(text, nl=False)


@app.command("time")
def time_cmd(
    day: str = typer.Argument("", help="YYYY-MM-DD, default today"),
    client: str = typer.Option("", help="Default: every client"),
):
    """Print a day's time per client, in billable steps."""
    from . import service, timetrack
    from .config import settings
    from .db import session

    tz = ZoneInfo(settings().timezone)
    try:
        d = date.fromisoformat(day) if day else datetime.now(tz).date()
    except ValueError:
        _fail("The day must be YYYY-MM-DD.")
    with session() as db:
        clients = sorted({p.client or timetrack.NO_CLIENT for p in service.projects(db)})
        if client:
            clients = [c for c in clients if c.lower() == client.lower()]
        if not clients:
            _fail("No projects yet.")
        for c in clients:
            v = timetrack.day_own(db, c, d)
            total = v["minutes"]
            typer.echo(f"{c} — {d.isoformat()} — {int(total // 60)}h {int(total % 60):02d}m")
            for r in v["rows"]:
                s, e = r["start"].astimezone(tz), r["end"].astimezone(tz)
                what = r["tracker_id"] or r["note"] or "no ticket"
                typer.echo(f"  {s:%H:%M}-{e:%H:%M}  {r['minutes']:>4.0f}m  {r['project']}  {what}")
            for folder in v["unassigned"]:
                typer.echo(f"  (folder not matched to a project: {folder})")


if __name__ == "__main__":
    app()
