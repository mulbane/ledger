"""The `ledger` command, the schema, the demo data and the leak check."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from sqlalchemy.engine import make_url
from typer.testing import CliRunner

from ledger import service, tokens
from ledger.cli import app
from ledger.config import settings
from ledger.db import engine, session

ROOT = Path(__file__).resolve().parent.parent


def run(*args):
    return CliRunner().invoke(app, list(args))


def test_add_configure_and_refusals():
    r = run("add", "billing-api", "--client", "Acme Robotics", "--dirs", "billing-api,billing")
    assert r.exit_code == 0 and "added billing-api for Acme Robotics" in r.output
    r = run("add", "acme/billing")
    assert r.exit_code == 1 and "not owner/repo" in r.output
    r = run("configure", "billing-api", "--priority", "1", "--rules", "Never touch migrations.")
    assert r.exit_code == 0 and "priority=1" in r.output
    with session() as db:
        p = service.find(db, "billing-api")
        assert p.dirs == ["billing-api", "billing"] and p.rules == "Never touch migrations."
    assert run("configure", "nope", "--priority", "2").exit_code == 1


def test_token_new_prints_once_and_stores_a_hash():
    r = run("token", "new", "--name", "laptop")
    assert r.exit_code == 0
    token = r.output.strip().splitlines()[0]
    assert token.startswith(tokens.PREFIX) and tokens.valid(token)
    listing = run("token", "list").output
    assert "laptop" in listing and token not in listing
    assert run("token", "revoke", "999").exit_code == 1
    with session() as db:
        tid = tokens.listing(db)[0].id
    assert run("token", "revoke", str(tid)).exit_code == 0 and not tokens.valid(token)


def test_seed_demo_fills_an_empty_database_once(board):
    r = run("seed-demo")
    assert r.exit_code == 0 and "seeded 5 projects" in r.output, r.output
    assert run("seed-demo").exit_code == 1, "not twice by accident"
    page = board.get("/?client=Acme Robotics").text
    assert "ACME-42" in page
    assert "Globex" in board.get("/projects?client=Globex").text
    assert run("time").exit_code == 0


def test_backup_copies_the_sqlite_database(tmp_path):
    backend = make_url(settings().database_url).get_backend_name()
    if backend != "sqlite":
        r = run("backup", str(tmp_path / "x.db"))
        dump = "pg_dump" if backend == "postgresql" else "mariadb-dump"
        assert r.exit_code == 0 and dump in r.output
        return
    run("add", "billing-api")
    engine().dispose()
    target = tmp_path / "copy.db"
    r = run("backup", str(target))
    assert r.exit_code == 0 and target.exists() and target.stat().st_size > 0
    assert run("backup", str(target)).exit_code == 1, "never overwrites"


def test_the_migration_matches_the_models():
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    from ledger.models import Base

    with engine().connect() as c:
        diff = compare_metadata(MigrationContext.configure(c), Base.metadata)
    assert diff == [], diff


def test_the_leak_check_names_files_and_lines_never_terms(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "ok.txt").write_text("nothing to see\n")
    (repo / "bad.txt").write_text("line one\nmentions Initech here\nsee AB-12\n")
    (repo / "fine.txt").write_text("a crab-cake and initechnology\n")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    deny = tmp_path / "deny.txt"
    deny.write_text("# comment\ninitech\nab-\n\n")
    script = ROOT / "scripts" / "check_leaks.py"
    env = {**os.environ, "LEDGER_DENYLIST_FILE": str(deny)}
    r = subprocess.run(
        [sys.executable, str(script)], cwd=repo, env=env, capture_output=True, text=True
    )
    assert r.returncode == 1
    assert (
        "bad.txt:2: denied term #1" in r.stdout and "initech" not in (r.stdout + r.stderr).lower()
    )
    env = {**os.environ, "LEDGER_DENYLIST": "nothing-matches\n"}
    env.pop("LEDGER_DENYLIST_FILE", None)
    r = subprocess.run(
        [sys.executable, str(script)], cwd=repo, env=env, capture_output=True, text=True
    )
    assert r.returncode == 0, r.stdout
    env.pop("LEDGER_DENYLIST")
    r = subprocess.run(
        [sys.executable, str(script)], cwd=repo, env=env, capture_output=True, text=True
    )
    assert r.returncode == 2, "no deny-list is an error, not a pass"


def test_version():
    from typer.testing import CliRunner

    from ledger import __version__
    from ledger.cli import app

    r = CliRunner().invoke(app, ["--version"])
    assert r.exit_code == 0 and r.output.strip() == __version__


def test_an_unwritable_database_folder_says_what_to_do(tmp_path):
    import pytest

    from ledger.db import check_writable, unwritable_sqlite_folder

    assert unwritable_sqlite_folder(f"sqlite:///{tmp_path}/ledger.db") is None
    assert unwritable_sqlite_folder("postgresql+psycopg://u:p@h/db") is None
    with pytest.raises(SystemExit) as e:
        check_writable(f"sqlite:///{tmp_path}/missing/ledger.db")
    assert "doesn't exist" in str(e.value) and "LEDGER_DATABASE_URL" in str(e.value)


def test_user_create_can_read_the_password_from_stdin():
    """`docker exec ledger ledger user create` has no terminal for a prompt."""
    from ledger import users
    from ledger.db import session

    r = CliRunner().invoke(
        app, ["user", "create", "bob", "--password-stdin"], input="a-long-enough-password\n"
    )
    assert r.exit_code == 0, r.output
    with session() as db:
        assert users.verify(db, "bob", "a-long-enough-password") is not None


def test_the_importers_say_plainly_when_ledger_is_unreachable(tmp_path, monkeypatch):
    import subprocess
    import sys

    from ledger import config
    from ledger.sources import claude_code, codex

    monkeypatch.setenv("LEDGER_BOARD_URL", "http://127.0.0.1:9")  # nothing listens there
    config.reset()
    token = tmp_path / "token"
    token.write_text("ldg_test")
    home = tmp_path / "home"
    session_line = (
        '{"type":"user","timestamp":"2026-03-09T10:00:00Z","cwd":"/w/billing-api",'
        '"gitBranch":"dev","sessionId":"s1","message":{"role":"user","content":"x"}}\n'
    )
    (home / ".claude" / "projects" / "p").mkdir(parents=True)
    (home / ".claude" / "projects" / "p" / "s1.jsonl").write_text(session_line)
    for module in (claude_code, codex):
        script = tmp_path / f"{module.__name__.rsplit('.', 1)[1]}-import.py"
        script.write_text(module.import_script())
        r = subprocess.run(
            [sys.executable, str(script), "--since", "2026-01-01"],
            capture_output=True,
            text=True,
            env={"HOME": str(home), "LEDGER_TOKEN_FILE": str(token), "PATH": "/usr/bin:/bin"},
            timeout=60,
        )
        assert "Traceback" not in r.stderr, r.stderr
        if "couldn't reach Ledger" in r.stderr:
            assert r.returncode == 1 and "Nothing was lost" in r.stderr
    monkeypatch.delenv("LEDGER_BOARD_URL")
    config.reset()


def test_export_from_the_command_line(tmp_path):
    import json

    with session() as db:
        service.add_project(db, "billing-api", client="Acme Robotics")
    r = run("export", "time", "--since", "2026-03-01", "--until", "2026-03-02")
    assert r.exit_code == 0 and r.output.startswith("date,start,end,minutes")
    out = tmp_path / "all.json"
    r = run("export", "all", "-o", str(out))
    assert (
        r.exit_code == 0
        and json.loads(out.read_text())["tables"]["projects"][0]["name"] == "billing-api"
    )
    assert run("export", "nonsense").exit_code == 1


def test_every_command_is_documented():
    """docs/cli.md names every command, so the docs keep up with what's added."""
    import typer.main

    text = (ROOT / "docs" / "cli.md").read_text()

    def leaves(cmd, path):
        subs = getattr(cmd, "commands", None)
        if not subs:
            yield path
            return
        for name, sub in subs.items():
            if not getattr(sub, "hidden", False):
                yield from leaves(sub, f"{path} {name}")

    missing = [p for p in leaves(typer.main.get_command(app), "ledger") if p not in text]
    assert not missing, f"not in docs/cli.md: {missing}"


def test_the_demo_shows_every_kind_of_client():
    """seed-demo has something for each feature: trackers entered by hand and by a session, a
    company without tickets holding a sub-client with a weekly standup, a day copied from the
    tracker with time left unbilled, and estimates from commit history."""
    from datetime import timedelta

    from ledger import service, spent, timetrack, tracker
    from ledger.db import session

    assert run("seed-demo").exit_code == 0
    with session() as db:
        assert tracker.get(db, "Acme Robotics")["entry"] == "hand"
        assert tracker.get(db, "Globex")["entry"] == "session"
        assert service.parent_of(db, "Initech Labs") == "Initech"
        assert not service.branch_tickets(db, "Initech")
        assert service.standup_weekdays(db, "Initech Labs") == {0}
        assert service.standup_weekdays(db, "Initech") == set()
        copied = [
            v
            for v in (
                timetrack.day(
                    db, "Acme Robotics", timetrack.datetime.now().date() - timedelta(days=n)
                )
                for n in range(1, 8)
            )
            if v["entered"] and v["entered"]["from_tracker"]
        ]
        assert copied and copied[0]["not_billed"], "a copied day, with unbilled time kept"
        assert spent.summary(db, "billing-api")["estimated"] > 0


def test_entered_days_table_is_renamed_on_upgrade(tmp_path):
    """0.2 renames toggl_days to entered_days: a database from 0.1 keeps its entered days."""
    import sqlalchemy as sa
    from alembic import command
    from alembic.config import Config

    url = f"sqlite:///{tmp_path / 'old.db'}"
    cfg = Config()
    cfg.set_main_option("script_location", str(ROOT / "src" / "ledger" / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "0005")
    eng = sa.create_engine(url)
    with eng.begin() as c:
        c.execute(
            sa.text(
                "INSERT INTO toggl_days (client, day, minutes, rows_hash, from_tracker, "
                "entered_by, entered_at) VALUES "
                "('Acme', '2026-01-05', 60, '', 0, 'test', '2026-01-05 10:00:00')"
            )
        )
    command.upgrade(cfg, "head")
    with eng.begin() as c:
        names = sa.inspect(c).get_table_names()
        assert "entered_days" in names and "toggl_days" not in names
        assert c.execute(sa.text("SELECT client FROM entered_days")).scalar() == "Acme"
