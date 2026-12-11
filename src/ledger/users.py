"""People who sign in to the board with `auth_mode = "local"`, and the first-run setup code.

Passwords are hashed with argon2; nothing else about them is stored. Until the first user exists,
`/setup` accepts a one-time setup code that the server prints to its log at startup.
"""

from __future__ import annotations

import logging
import secrets
from datetime import UTC, datetime

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .models import Meta, User

log = logging.getLogger("ledger")
MIN_PASSWORD = 8
_hasher = PasswordHasher()
_setup_code: str | None = None


class Refused(Exception):
    pass


def _check(username: str, password: str, *, strict: bool) -> str:
    name = (username or "").strip()
    if not name or len(name) > 100 or any(c.isspace() for c in name):
        raise Refused("A username is one word of at most 100 characters.")
    if strict and len(password or "") < MIN_PASSWORD:
        raise Refused(f"A password needs at least {MIN_PASSWORD} characters.")
    return name


def count(db: Session) -> int:
    return db.scalar(select(func.count(User.id))) or 0


def find(db: Session, username: str) -> User | None:
    return db.scalar(
        select(User).where(func.lower(User.username) == (username or "").strip().lower())
    )


def create(db: Session, username: str, password: str, *, strict: bool = True) -> User:
    name = _check(username, password, strict=strict)
    if find(db, name):
        raise Refused(f"{name} already exists.")
    u = User(username=name, password_hash=_hasher.hash(password))
    db.add(u)
    db.flush()
    return u


def set_password(db: Session, username: str, password: str) -> User:
    u = find(db, username)
    if u is None:
        raise Refused(f"No user {username!r}.")
    _check(u.username, password, strict=True)
    u.password_hash = _hasher.hash(password)
    return u


def verify(db: Session, username: str, password: str) -> User | None:
    u = find(db, username)
    if u is None:
        _hasher.hash(password or "x")  # about the same time whether or not the user exists
        return None
    try:
        _hasher.verify(u.password_hash, password or "")
    except (VerificationError, InvalidHashError):
        return None
    if _hasher.check_needs_rehash(u.password_hash):
        u.password_hash = _hasher.hash(password)
    u.last_login_at = datetime.now(UTC)
    return u


def fingerprint(u: User) -> str:
    """Changes whenever the password does, so a password change signs out old sessions."""
    import hashlib

    return hashlib.sha256(u.password_hash.encode()).hexdigest()[:16]


# ---- the first run ------------------------------------------------------------------------


def setup_code(db: Session) -> str | None:
    """The one-time setup code while no user exists (made once per process), else None."""
    global _setup_code
    if count(db):
        _setup_code = None
        return None
    if _setup_code is None:
        _setup_code = "-".join(secrets.token_hex(3) for _ in range(3))
    return _setup_code


def announce(db: Session) -> None:
    """Print the setup code to the log at startup, when there's no user yet."""
    code = setup_code(db)
    if code:
        log.warning(
            "No users yet. Open the board's /setup page and enter this one-time setup code: %s",
            code,
        )


def check_setup_code(db: Session, code: str) -> bool:
    expected = setup_code(db)
    return bool(expected) and secrets.compare_digest((code or "").strip(), expected)


# ---- the session secret -------------------------------------------------------------------


def session_secret(db: Session) -> str:
    """LEDGER_SESSION_SECRET if set, else one generated on first use and kept in the database."""
    from .config import settings

    if settings().session_secret:
        return settings().session_secret
    row = db.get(Meta, "session_secret")
    if row is None:
        row = Meta(key="session_secret", value=secrets.token_urlsafe(48))
        db.add(row)
        db.flush()
    return row.value
