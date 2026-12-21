"""One database connection per request (#70). A page that held one connection while it waited for
a second could, with enough pages at once, leave every request waiting on the others until they
all timed out with a 500, /healthz included."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from ledger import db, demo, service, sso
from ledger.db import session


@pytest.fixture
def seeded(board):
    with session() as s:
        demo.seed(s)
    return board


def _pages(client) -> list[str]:
    with session() as s:
        projects = [p.name for p in service.projects(s)]
        clients = sorted({p.client for p in service.projects(s) if p.client})
    yesterday = (datetime.now(UTC) - timedelta(days=1)).date().isoformat()
    pages = [
        "/",
        f"/?day={yesterday}",
        "/projects",
        "/standups",
        "/people",
        "/time",
        f"/time/{yesterday}",
        "/week",
        "/tokens",
        "/settings",
        "/connect",
        "/healthz",
        "/export/time.csv",
        "/export/tokens.csv",
    ]
    pages += [f"/projects/{name}" for name in projects]
    for c in [*clients, "All clients"]:
        pages += [
            f"/?client={c}",
            f"/?client={c}&day={yesterday}",
            f"/projects?client={c}",
            f"/standups?client={c}",
            f"/people?client={c}",
            f"/time?client={c}",
            f"/week?client={c}",
            f"/tokens?client={c}",
        ]
    return pages


def test_every_page_holds_one_database_connection_at_most(seeded):
    held = peak = 0

    def out(*_):
        nonlocal held, peak
        held += 1
        peak = max(peak, held)

    def back(*_):
        nonlocal held
        held -= 1

    pool = db.engine().pool
    event.listen(pool, "checkout", out)
    event.listen(pool, "checkin", back)
    try:
        over = {}
        for path in _pages(seeded):
            peak = held = 0
            r = seeded.get(path)
            assert r.status_code == 200, (path, r.status_code)
            if peak > 1:
                over[path] = peak
    finally:
        event.remove(pool, "checkout", out)
        event.remove(pool, "checkin", back)
    assert over == {}, "pages holding more than one connection at once"


@pytest.fixture
def small_pool(monkeypatch):
    """Two connections, no overflow, and a 3-second wait: a lock-up shows in seconds."""
    url = db.engine().url
    small = create_engine(url, pool_size=2, max_overflow=0, pool_timeout=3)
    if url.get_backend_name() == "sqlite":
        db._sqlite_setup(small)
    monkeypatch.setattr(db, "_engine", small)
    monkeypatch.setattr(db, "_Session", sessionmaker(small, expire_on_commit=False))
    yield
    small.dispose()


def test_a_burst_of_pages_doesnt_lock_up_the_connections(seeded, small_pool):
    paths = ["/", "/projects", "/standups", "/time", "/week", "/people"] * 3
    with ThreadPoolExecutor(len(paths)) as pool:
        codes = list(pool.map(lambda p: seeded.get(p).status_code, paths))
    assert codes == [200] * len(paths)
    assert seeded.get("/healthz").status_code == 200


def test_healthz_answers_while_every_pooled_connection_is_busy(seeded, small_pool):
    sso.forget()  # the sign-in settings are read again, as they are every few seconds
    held = [db.engine().connect() for _ in range(2)]  # the whole pool, as a burst of pages would
    try:
        started = datetime.now(UTC)
        r = seeded.get("/healthz")
        assert (r.status_code, r.text) == (200, "ok")
        assert datetime.now(UTC) - started < timedelta(seconds=2), "not queued behind the pages"
    finally:
        for c in held:
            c.close()


def test_healthz_says_when_the_database_doesnt_answer(anonymous, monkeypatch):
    class Down:
        def connect(self):
            raise OSError("connection refused")

    monkeypatch.setattr(db, "_health", Down())
    r = anonymous.get("/healthz")
    assert (r.status_code, r.text) == (503, "database unavailable")
