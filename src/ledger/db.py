"""The database: SQLite by default, Postgres or MariaDB when `LEDGER_DATABASE_URL` says so.

Every time is stored as UTC (`UTCDateTime`) and read back as an aware UTC datetime, on SQLite and
MariaDB too (both store it naive), to the microsecond everywhere.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import DateTime, create_engine, event, text
from sqlalchemy.dialects import mysql
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool
from sqlalchemy.types import TypeDecorator

from .config import settings

# Databases without a time zone in their datetime column: Ledger stores naive UTC there.
NAIVE_DIALECTS = frozenset({"sqlite", "mysql", "mariadb"})
MARIADB_BACKENDS = frozenset({"mysql", "mariadb"})


class UTCDateTime(TypeDecorator):
    """Aware datetimes in, aware UTC datetimes out. A naive value is taken as UTC."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name in MARIADB_BACKENDS:
            return dialect.type_descriptor(mysql.DATETIME(fsp=6))  # plain DATETIME drops fractions
        return dialect.type_descriptor(self.impl)

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        value = value.astimezone(UTC)
        return value.replace(tzinfo=None) if dialect.name in NAIVE_DIALECTS else value

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)


def utcnow() -> datetime:
    return datetime.now(UTC)


_engine: Engine | None = None
_Session: sessionmaker | None = None
#: The session this request (or command) opened first, for `reading()` to share.
_open: ContextVar[Session | None] = ContextVar("ledger_session", default=None)


def _sqlite_setup(engine: Engine) -> None:
    """Real transactions (and SAVEPOINTs) on pysqlite, WAL, foreign keys, a busy timeout."""

    @event.listens_for(engine, "connect")
    def _connect(dbapi_conn, _record):
        dbapi_conn.isolation_level = None
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA busy_timeout=5000")
        with suppress(Exception):
            cur.execute("PRAGMA journal_mode=WAL")
        cur.close()

    @event.listens_for(engine, "begin")
    def _begin(conn):
        conn.exec_driver_sql("BEGIN")


def make_engine(url: str, *, pooled: bool = True) -> Engine:
    """The engine for a database URL. `pooled=False`: a fresh connection each time, closed after."""
    u = make_url(url)
    pool = {} if pooled else {"poolclass": NullPool}
    if u.get_backend_name() in MARIADB_BACKENDS:
        if "charset" not in u.query:  # full UTF-8, whatever the driver or server defaults to
            u = u.update_query_dict({"charset": "utf8mb4"})
        return create_engine(u, pool_pre_ping=pooled, **pool)
    if u.get_backend_name() == "sqlite":
        if u.database and u.database != ":memory:":
            Path(u.database).expanduser().parent.mkdir(parents=True, exist_ok=True)
        engine = create_engine(url, connect_args={"check_same_thread": False}, **pool)
        _sqlite_setup(engine)
        return engine
    return create_engine(url, pool_pre_ping=pooled, **pool)


def unwritable_sqlite_folder(url: str) -> str | None:
    """The folder a SQLite URL points into, when this process can't create files there."""
    from sqlalchemy.engine import make_url

    u = make_url(url)
    if u.get_backend_name() != "sqlite" or not u.database or u.database == ":memory:":
        return None
    folder = os.path.dirname(os.path.abspath(u.database)) or "."
    if os.path.isdir(folder) and os.access(folder, os.W_OK | os.X_OK):
        return None
    return folder


def check_writable(url: str) -> None:
    """Fail with what to do, instead of SQLite's 'unable to open database file'."""
    folder = unwritable_sqlite_folder(url)
    if folder is None:
        return
    uid = os.getuid() if hasattr(os, "getuid") else None
    exists = os.path.isdir(folder)
    lines = [
        f"Ledger can't write its database in {folder}"
        + ("" if exists else " (the folder doesn't exist)")
        + (f", running as user {uid}." if uid is not None else "."),
    ]
    if folder == "/data":
        lines += [
            "In Docker, /data is the folder or volume you mounted. If it's a folder on a Linux",
            "host, either let the container's user write to it:",
            "    sudo chown 10001 <your folder>",
            "or run the container as yourself by adding:",
            '    --user "$(id -u):$(id -g)"',
        ]
    else:
        lines.append("Create the folder, or set LEDGER_DATABASE_URL to a folder you can write to.")
    raise SystemExit("\n".join(lines))


def engine() -> Engine:
    global _engine, _Session
    if _engine is None:
        _engine = make_engine(settings().database_url)
        _Session = sessionmaker(_engine, expire_on_commit=False)
    return _engine


_health: Engine | None = None


def reachable() -> bool:
    """Whether the database answers, on a connection of its own: outside the pool, so a health
    check gets its answer even while every pooled connection is busy with pages (#70)."""
    global _health
    if _health is None:
        _health = make_engine(settings().database_url, pooled=False)
    try:
        with _health.connect() as c:
            c.execute(text("SELECT 1"))
    except Exception:
        return False
    return True


def reset() -> None:
    """Forget the engine (tests, or after the database URL changed)."""
    global _engine, _Session, _health
    if _engine is not None:
        _engine.dispose()
    if _health is not None:
        _health.dispose()
    _engine, _Session, _health = None, None, None


@contextmanager
def session() -> Iterator[Session]:
    engine()
    assert _Session is not None
    s = _Session()
    first = _open.set(s) if _open.get() is None else None
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        if first is not None:
            _open.reset(first)
        s.close()


@contextmanager
def reading() -> Iterator[Session]:
    """A session for reading: the one already open in this request, if there is one, else its
    own. A page's helpers and its template's filters read through this, so a request holds one
    connection however much it reads (#70). Holding one while waiting for a second let a burst of
    pages use up the pool, each waiting on the others until they all timed out. Never for
    writes: it doesn't commit, and changes made here would go with the outer session."""
    s = _open.get()
    if s is not None:
        yield s
        return
    with session() as s:
        yield s


def migrate(url: str | None = None) -> None:
    """Bring the schema up to date (Alembic)."""
    from alembic import command
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
    cfg.set_main_option("sqlalchemy.url", (url or settings().database_url).replace("%", "%%"))
    command.upgrade(cfg, "head")
