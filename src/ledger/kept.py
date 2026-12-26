"""What a page read works out once (#105).

A page asks for the same things many times over: each client's day (the week, each day's
rounding carry, the days not entered), its tracker, the clients inside it. While a page is read
(`page_read`, around GET and HEAD), each is worked out once and kept; anything written in the
meantime (a flush with changes) forgets them all. Outside a page read nothing is kept.
"""

from __future__ import annotations

from collections.abc import Callable, Hashable
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from sqlalchemy import event
from sqlalchemy.orm import Session

_KEPT: ContextVar[dict | None] = ContextVar("ledger_kept", default=None)


@contextmanager
def page_read():
    token = _KEPT.set({})
    try:
        yield
    finally:
        _KEPT.reset(token)


def kept(key: Hashable, make: Callable[[], Any], copy: Callable[[Any], Any] | None = None) -> Any:
    """`make()`, once per page read for `key`. `copy` gives each caller its own copy of what's
    kept, for values a caller may change."""
    memo = _KEPT.get()
    if memo is None:
        return make()
    if key not in memo:
        memo[key] = make()
    return copy(memo[key]) if copy else memo[key]


@event.listens_for(Session, "after_flush")
def _forget(session: Session, _context) -> None:
    memo = _KEPT.get()
    if memo and (session.new or session.dirty or session.deleted):
        memo.clear()
