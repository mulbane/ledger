"""API tokens for MCP and the activity endpoints.

A token is shown once when it's made (`ledger token new`); only its SHA-256 is stored, so a copy
of the database can't be used to call Ledger. Tokens are random and long, so a fast hash is
enough. `LEDGER_API_TOKEN` still works as a bootstrap token, compared in constant time.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import settings
from .models import ApiToken

PREFIX = "ldg_"


def shown(token: str) -> str:
    """As much of a token as the board shows: Ledger's own (`ldg_` and 6 random characters), or
    the first 4 characters of one made elsewhere (all of it secret), enough to tell them apart."""
    return token[:10] if token.startswith(PREFIX) else token[:4]


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new(db: Session, name: str) -> tuple[ApiToken, str]:
    token = PREFIX + secrets.token_urlsafe(32)
    row = ApiToken(
        name=(name or "token").strip()[:100], prefix=shown(token), token_hash=_hash(token)
    )
    db.add(row)
    db.flush()
    return row, token


def revoke(db: Session, token_id: int) -> ApiToken:
    row = db.get(ApiToken, int(token_id))
    if row is None:
        raise LookupError(f"No token #{token_id}.")
    if row.revoked_at is None:
        row.revoked_at = datetime.now(UTC)
    return row


def listing(db: Session) -> list[ApiToken]:
    return list(db.scalars(select(ApiToken).order_by(ApiToken.id)))


def bootstrap() -> dict | None:
    """The token set by LEDGER_API_TOKEN, if any, as the board shows it (never the value)."""
    boot = settings().api_token
    if not boot:
        return None
    return {"prefix": shown(boot), "adopted": _adopted(boot)}


def _adopted(token: str) -> bool:
    from .db import session

    with session() as db:
        return db.scalar(select(ApiToken.id).where(ApiToken.token_hash == _hash(token))) is not None


def adopt(db: Session, token: str, name: str) -> ApiToken:
    """Keep an existing token (e.g. the bootstrap one) as a named, revocable token: only its
    hash is stored. The token itself doesn't change, so nothing using it has to."""
    token = (token or "").strip()
    if len(token) < 20:
        raise ValueError("That doesn't look like a token.")
    if db.scalar(select(ApiToken.id).where(ApiToken.token_hash == _hash(token))):
        raise ValueError("That token is already stored.")
    row = ApiToken(
        name=(name or "token").strip()[:100], prefix=shown(token), token_hash=_hash(token)
    )
    db.add(row)
    return row


def bearer(value: str | None) -> str:
    value = (value or "").strip()
    return value[7:].strip() if value.lower().startswith("bearer ") else ""


def valid(token: str) -> bool:
    """A bootstrap token from the settings, or a stored token that isn't revoked."""
    if not token:
        return False
    boot = settings().api_token
    if boot and hmac.compare_digest(token.encode(), boot.encode()):
        return True
    from .db import session

    with session() as db:
        row = db.scalar(
            select(ApiToken).where(
                ApiToken.token_hash == _hash(token), ApiToken.revoked_at.is_(None)
            )
        )
        if row is None:
            return False
        now = datetime.now(UTC)
        if row.last_used_at is None or now - row.last_used_at > timedelta(minutes=5):
            row.last_used_at = now
        return True
