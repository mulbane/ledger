"""Single sign-on set up from the board (Settings → Sign-in).

The OIDC settings can come from three places, in this order: the environment or `ledger.toml`
(an operator's choice, shown read-only on the board), then what was saved on the board, then the
defaults. Sign-in switches to SSO from the board only after a test sign-in with exactly the
current settings has worked, so a typo can't lock everyone out; password sign-in can stay on
beside it.
"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.exc import DBAPIError

from . import config
from .config import settings
from .db import session
from .models import Meta

#: Settings the board may set, when the environment or ledger.toml doesn't.
FIELDS = (
    "oidc_issuer",
    "oidc_client_id",
    "oidc_client_secret",
    "oidc_scopes",
    "oidc_group",
    "oidc_groups_claim",
)
REQUIRED = ("oidc_issuer", "oidc_client_id", "oidc_client_secret")
#: Board-only switches.
ENABLED, PASSWORDS, TESTED = "sso_enabled", "sso_passwords", "sso_tested"
#: Board values live in the `meta` table under this prefix.
PREFIX = "board."

_cache: dict = {"at": 0.0, "values": None}
CACHE_SECONDS = 5


@dataclass
class Config:
    values: dict = field(default_factory=dict)
    sources: dict = field(
        default_factory=dict
    )  # name -> "environment" | "ledger.toml" | "board" | "default"
    enabled: bool = False  # switched on from the board
    passwords: bool = True  # password sign-in kept beside SSO (board-enabled SSO only)
    tested: str = ""

    def __getattr__(self, name):
        try:
            return self.__dict__["values"][name]
        except KeyError:
            raise AttributeError(name) from None

    def missing(self) -> list[str]:
        return [n for n in REQUIRED if not self.values.get(n)]

    def complete(self) -> bool:
        return not self.missing()

    def fingerprint(self) -> str:
        """What a test sign-in proved: the provider, the client and what's asked of it."""
        parts = [self.values.get(n) or "" for n in FIELDS]
        return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()

    def locked(self, name: str) -> bool:
        """Set by the operator (environment or ledger.toml): read-only on the board."""
        return self.sources.get(name) in ("environment", "ledger.toml")


def _board() -> dict[str, str]:
    now = time.monotonic()
    if _cache["values"] is not None and now - _cache["at"] < CACHE_SECONDS:
        return _cache["values"]
    try:
        with session() as db:
            rows = db.scalars(select(Meta).where(Meta.key.startswith(PREFIX)))
            values = {r.key[len(PREFIX) :]: r.value or "" for r in rows}
    except DBAPIError:
        # No tables yet (a database before its first migration): nothing set from the board.
        return {}
    _cache.update(at=now, values=values)
    return values


def forget() -> None:
    _cache.update(at=0.0, values=None)


def get() -> Config:
    s, board = settings(), _board()
    cfg = Config()
    for name in FIELDS:
        source = config.source(name)
        if source == "default" and board.get(name):
            cfg.values[name], cfg.sources[name] = board[name], "board"
        else:
            cfg.values[name], cfg.sources[name] = getattr(s, name), source
    cfg.enabled = board.get(ENABLED) == "1"
    cfg.passwords = board.get(PASSWORDS, "1") == "1"
    cfg.tested = board.get(TESTED, "")
    return cfg


def save(values: dict[str, str | None]) -> None:
    """Store board values; None leaves one as it is, "" clears it."""
    with session() as db:
        for key, value in values.items():
            if value is None:
                continue
            row = db.get(Meta, PREFIX + key)
            if row is None:
                db.add(Meta(key=PREFIX + key, value=value))
            else:
                row.value = value
    forget()


def scopes(cfg: Config) -> str:
    asked = (cfg.values.get("oidc_scopes") or "").split()
    return " ".join(["openid", *[s for s in asked if s != "openid"]])


def in_group(claims: dict, claim: str, group: str) -> bool:
    """Exact membership: a list claim must contain the group; a string claim is split on commas
    and spaces. Never a substring match (`dev` isn't `devops`)."""
    value = claims.get(claim)
    if isinstance(value, str):
        value = [v for v in value.replace(",", " ").split() if v]
    if not isinstance(value, list | tuple):
        return False
    return group in [str(v) for v in value]
