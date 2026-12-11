"""`ledger db move`: copy everything to another database (SQLite, Postgres or MariaDB).

The source is only read. The target is brought to the current schema, must be empty (unless
forced, which empties it first), and gets every table in dependency order, one transaction per
table. Then the row counts are compared table by table.
"""

from __future__ import annotations

import os
from collections.abc import Callable

from sqlalchemy import Engine, func, select, text
from sqlalchemy.engine import URL, make_url

from .db import make_engine, migrate
from .models import Base

BATCH = 1000


class Refused(Exception):
    pass


def masked(url: str | URL) -> str:
    """The URL as it can be printed: any password replaced by ***."""
    return make_url(url).render_as_string(hide_password=True)


def _where(url: str) -> tuple:
    """What identifies a database, to refuse moving one onto itself."""
    u = make_url(url)
    if u.get_backend_name() == "sqlite":
        return ("sqlite", os.path.realpath(os.path.expanduser(u.database or "")))
    return (u.get_backend_name(), (u.host or "").lower(), u.port, u.database)


def _counts(engine: Engine) -> dict[str, int]:
    with engine.connect() as c:
        return {
            t.name: c.scalar(select(func.count()).select_from(t))
            for t in Base.metadata.sorted_tables
        }


def _at_head(engine: Engine) -> bool:
    from pathlib import Path

    from alembic.config import Config
    from alembic.migration import MigrationContext
    from alembic.script import ScriptDirectory

    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
    head = ScriptDirectory.from_config(cfg).get_current_head()
    with engine.connect() as c:
        return MigrationContext.configure(c).get_current_revision() == head


def _reset_sequences(engine: Engine) -> None:
    """Postgres: move each id sequence past the copied rows, so new rows don't clash. (SQLite and
    MariaDB take the next id from the rows themselves.)"""
    if engine.dialect.name != "postgresql":
        return
    with engine.begin() as c:
        for t in Base.metadata.sorted_tables:
            pk = list(t.primary_key.columns)
            if len(pk) != 1 or pk[0].autoincrement is False or pk[0].type.python_type is not int:
                continue
            c.execute(
                text(
                    f"SELECT setval(pg_get_serial_sequence('{t.name}', '{pk[0].name}'), "
                    f'COALESCE(MAX("{pk[0].name}"), 1), MAX("{pk[0].name}") IS NOT NULL) '
                    f'FROM "{t.name}"'
                )
            )


def move(
    source_url: str,
    target_url: str,
    *,
    force: bool = False,
    batch: int = BATCH,
    say: Callable[[str], None] = print,
) -> dict[str, tuple[int, int]]:
    """Copy every table from source to target. Returns {table: (source rows, target rows)}."""
    if _where(source_url) == _where(target_url):
        raise Refused("The target is the database Ledger is using now; pick another one.")
    source = make_engine(source_url)
    target = None
    try:
        if not _at_head(source):
            raise Refused("The current database isn't on the latest schema: run `ledger migrate`.")
        migrate(target_url)
        target = make_engine(target_url)
        holding = {name: n for name, n in _counts(target).items() if n}
        if holding and not force:
            listed = ", ".join(f"{name} ({n})" for name, n in holding.items())
            raise Refused(f"The target already holds data: {listed}. Pass --force to replace it.")
        if holding:
            with target.begin() as c:
                for t in reversed(Base.metadata.sorted_tables):
                    c.execute(t.delete())
        for t in Base.metadata.sorted_tables:
            copied = 0
            order = list(t.primary_key.columns)
            with source.connect() as src, target.begin() as dst:
                rows = src.execution_options(yield_per=batch).execute(select(t).order_by(*order))
                for part in rows.partitions():
                    dst.execute(t.insert(), [dict(r._mapping) for r in part])
                    copied += len(part)
            say(f"copied {t.name}: {copied} rows")
        _reset_sequences(target)
        before, after = _counts(source), _counts(target)
        return {name: (before[name], after[name]) for name in before}
    finally:
        source.dispose()
        if target is not None:
            target.dispose()
