"""Tests run against a throwaway SQLite file, or against Postgres or MariaDB when
LEDGER_TEST_DATABASE_URL is set (its database name must contain "test": every table is emptied
before each test). The `ledger db move` round trip also needs LEDGER_TEST_POSTGRES_URL and
LEDGER_TEST_MARIADB_URL: two more databases with "test" in their names, wiped by that test."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

_TMP = tempfile.mkdtemp(prefix="ledger-tests-")
URL = os.environ.get("LEDGER_TEST_DATABASE_URL") or f"sqlite:///{Path(_TMP) / 'test.db'}"
os.environ["LEDGER_DATABASE_URL"] = URL
os.environ["LEDGER_CONFIG"] = str(Path(_TMP) / "no-such-ledger.toml")
for _k in [k for k in os.environ if k.startswith("LEDGER_")]:
    if _k not in ("LEDGER_DATABASE_URL", "LEDGER_CONFIG") and not _k.startswith("LEDGER_TEST_"):
        del os.environ[_k]
# The tests are written for a zone with daylight saving, and with a time tracker (Toggl) set.
os.environ["LEDGER_TIMEZONE"] = "America/Toronto"
os.environ["LEDGER_TIME_TRACKER"] = "Toggl"

from sqlalchemy import text  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402

if "test" not in (make_url(URL).database or ""):
    raise RuntimeError("LEDGER_TEST_DATABASE_URL must name a database with 'test' in it")

from ledger import config, db  # noqa: E402
from ledger.models import Base  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def schema():
    config.reset()
    db.reset()
    db.migrate()
    yield
    db.reset()


@pytest.fixture(autouse=True)
def clean():
    with db.engine().begin() as c:
        for table in reversed(Base.metadata.sorted_tables):
            c.execute(text(f"DELETE FROM {table.name}"))
    from ledger import timetrack

    timetrack._UNENTERED.clear()
    yield


@pytest.fixture
def s(monkeypatch):
    """The live settings, for a test to change (monkeypatch puts them back)."""
    return config.settings()


OWNER, PASSWORD = "owner", "correct-horse-battery"
ORIGIN = {"origin": "http://testserver"}


def signed_in(client):
    """Make the owner if needed and sign the client in."""
    from ledger import users
    from ledger.web import auth

    auth.throttle.failures.clear()
    with db.session() as s:
        if users.find(s, OWNER) is None:
            users.create(s, OWNER, PASSWORD)
    r = client.post(
        "/login",
        data={"username": OWNER, "password": PASSWORD, "next": "/"},
        headers=ORIGIN,
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    return client


@pytest.fixture
def app():
    from ledger.asgi import create_app

    return create_app()


@pytest.fixture
def anonymous(app):
    from fastapi.testclient import TestClient

    with TestClient(app, headers=ORIGIN) as c:
        yield c


@pytest.fixture
def board(app):
    """Signed in as the owner, posting from the board's own pages."""
    from fastapi.testclient import TestClient

    with TestClient(app, headers=ORIGIN) as c:
        yield signed_in(c)


@pytest.fixture
def stranger():
    """Signed in, but its form posts don't come from the board (no Origin or Referer)."""
    from fastapi.testclient import TestClient

    from ledger.asgi import create_app

    with TestClient(create_app()) as c:
        yield signed_in(c)
