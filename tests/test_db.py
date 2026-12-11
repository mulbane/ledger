"""The database layer on SQLite, Postgres and MariaDB alike, and `ledger db move`."""

from __future__ import annotations

import itertools
import os
from datetime import UTC, datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from ledger import demo, service, users
from ledger.cli import app
from ledger.config import settings
from ledger.db import make_engine, migrate, session
from ledger.models import ActivityEvent, Base, Project
from ledger.move import Refused, masked, move


def run(*args):
    return CliRunner().invoke(app, list(args))


def test_sub_second_times_survive():
    at = datetime(2026, 1, 15, 14, 30, 5, 123456, tzinfo=UTC)
    later = at.replace(microsecond=654321)  # same second: unique only by its fraction
    eastern = later.astimezone(timezone(timedelta(hours=-5)))
    with session() as db:
        db.add(ActivityEvent(at=at, event="prompt", session_id="s1", dir="billing-api"))
        db.add(ActivityEvent(at=eastern, event="prompt", session_id="s1", dir="billing-api"))
    with session() as db:
        got = list(db.scalars(select(ActivityEvent.at).order_by(ActivityEvent.at)))
        newest = db.scalar(select(func.max(ActivityEvent.at)))
    assert got == [at, later] and all(t.utcoffset() == timedelta(0) for t in got)
    assert newest == later


def test_names_compare_the_same_on_every_database():
    """Ledger matches project names and usernames without regard to case; the database itself
    compares text exactly everywhere (MariaDB's tables use utf8mb4_bin)."""
    with session() as db:
        service.add_project(db, "Billing", client="Café Globex")
        users.create(db, "Owner", "correct-horse-battery")
    with session() as db, pytest.raises(service.WriteRefused):
        service.add_project(db, "billing")
    with session() as db, pytest.raises(users.Refused):
        users.create(db, "owner", "correct-horse-battery")
    with session() as db:
        assert service.find(db, "BILLING").name == "Billing"
        assert users.find(db, "OWNER").username == "Owner"
        assert db.scalar(select(func.count()).where(Project.name == "billing")) == 0
        assert db.scalar(select(func.count()).where(Project.client == "Cafe Globex")) == 0
        assert db.scalar(select(func.count()).where(Project.client == "Café Globex")) == 1


# ---- ledger db move ----------------------------------------------------------------------


def _rows(url: str) -> dict[str, list[tuple]]:
    engine = make_engine(url)
    try:
        with engine.connect() as c:
            return {
                t.name: sorted(tuple(r) for r in c.execute(select(t)))
                for t in Base.metadata.sorted_tables
            }
    finally:
        engine.dispose()


def _fresh(url: str) -> str:
    """Create the database if it's missing and drop everything in it."""
    u = make_url(url)
    assert "test" in (u.database or ""), "only a database with 'test' in its name"
    backend = u.get_backend_name()
    server = make_engine(u._replace(database="postgres" if backend == "postgresql" else None))
    try:
        with server.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
            if backend == "postgresql":
                if not c.scalar(
                    text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": u.database}
                ):
                    c.execute(text(f'CREATE DATABASE "{u.database}"'))
            else:
                c.execute(
                    text(f"CREATE DATABASE IF NOT EXISTS `{u.database}` CHARACTER SET utf8mb4")
                )
    finally:
        server.dispose()
    engine = make_engine(url)
    try:
        Base.metadata.drop_all(engine)
        with engine.begin() as c:
            c.execute(text("DROP TABLE IF EXISTS alembic_version"))
    finally:
        engine.dispose()
    return url


def _seeded_sqlite(path) -> str:
    url = f"sqlite:///{path}"
    migrate(url)
    engine = make_engine(url)
    with Session(engine) as db:
        demo.seed(db)
        db.commit()
    engine.dispose()
    return url


POSTGRES = os.environ.get("LEDGER_TEST_POSTGRES_URL")
MARIADB = os.environ.get("LEDGER_TEST_MARIADB_URL")


@pytest.mark.skipif(
    not (POSTGRES and MARIADB), reason="needs LEDGER_TEST_POSTGRES_URL and LEDGER_TEST_MARIADB_URL"
)
def test_move_round_trip_sqlite_postgres_mariadb_sqlite(tmp_path):
    start = _seeded_sqlite(tmp_path / "start.db")
    expected = _rows(start)
    assert all(expected[t] for t in ("projects", "handoffs", "activity_events", "users"))
    steps = [start, _fresh(POSTGRES), _fresh(MARIADB), f"sqlite:///{tmp_path / 'end.db'}"]
    for source, target in itertools.pairwise(steps):
        counts = move(source, target, batch=7, say=lambda _: None)
        assert all(a == b for a, b in counts.values()), counts
        assert _rows(target) == expected, f"{masked(source)} -> {masked(target)}"
        assert _rows(source) == expected, "the source is never changed"
    for url in steps[1:3]:  # new rows after a move get fresh ids (Postgres: sequences reset)
        engine = make_engine(url)
        with Session(engine) as db:
            p = service.add_project(db, "after-the-move")
            db.commit()
            assert p.id > max(r[0] for r in expected["projects"])
        engine.dispose()


def test_move_refuses_a_target_with_data_unless_forced(tmp_path):
    source = settings().database_url
    assert run("seed-demo").exit_code == 0
    before = _rows(source)
    target = _seeded_sqlite(tmp_path / "busy.db")
    with session() as db:
        service.add_project(db, "only-in-source")
    with pytest.raises(Refused, match="already holds data"):
        move(source, target, say=lambda _: None)
    assert not any(p[1] == "only-in-source" for p in _rows(target)["projects"])
    r = run("db", "move", "--to", target)
    assert r.exit_code == 1 and "--force" in r.output
    r = run("db", "move", "--to", target, "--force")
    assert r.exit_code == 0, r.output
    assert "Every table matches" in r.output and f"LEDGER_DATABASE_URL={target}" in r.output
    moved = _rows(target)
    assert moved == _rows(source) and moved != before


def test_move_never_targets_the_database_in_use():
    with pytest.raises(Refused, match="using now"):
        move(settings().database_url, settings().database_url, force=True, say=lambda _: None)


def test_move_prints_urls_with_the_password_masked():
    shown = masked("postgresql+psycopg://ledger:s3cret-pw@db.example:5432/ledger")
    assert "s3cret-pw" not in shown and "ledger:***@db.example" in shown
    r = run("db", "move", "--to", "mysql+pymysql://ledger:s3cret-pw@127.0.0.1:1/ledger_test")
    assert "s3cret-pw" not in r.output and "***" in r.output and r.exit_code != 0


def test_mariadb_connections_use_full_utf8():
    engine = make_engine("mysql+pymysql://ledger:pw@127.0.0.1:3306/ledger")
    assert engine.url.query["charset"] == "utf8mb4"
    engine = make_engine("mysql+pymysql://ledger:pw@127.0.0.1:3306/ledger?charset=utf8mb4")
    assert engine.url.query["charset"] == "utf8mb4"
