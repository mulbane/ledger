"""Instance-wide settings: `ledger.toml` or `LEDGER_*` environment variables.

Precedence: environment, then the TOML file, then the defaults below. The TOML file is
`$LEDGER_CONFIG` if set, else `./ledger.toml` if it exists. Per-project values (client, folders,
priority, next step) live in the database and are edited on the board or with `ledger configure`.
"""

from __future__ import annotations

import os
import tomllib
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)

ENV_PREFIX = "LEDGER_"


def config_path() -> Path | None:
    explicit = os.environ.get("LEDGER_CONFIG")
    if explicit:
        return Path(explicit)
    local = Path("ledger.toml")
    return local if local.exists() else None


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix=ENV_PREFIX, extra="ignore")

    # ---- the instance -------------------------------------------------------------------
    title: str = "Ledger"
    board_url: str = "http://localhost:8000"
    # A link from each project's time spent to its history elsewhere (a project tracker, a
    # dashboard); {project} is replaced by the project's name. Empty: no link.
    history_url: str = ""
    host: str = "127.0.0.1"
    port: int = 8000
    trusted_proxies: str = "127.0.0.1"  # addresses whose X-Forwarded-For is believed
    serve_mcp: bool = True
    timezone: str = "UTC"

    # ---- storage ------------------------------------------------------------------------
    database_url: str = "sqlite:///./ledger.db"
    auto_migrate: bool = True

    # ---- access -------------------------------------------------------------------------
    auth_mode: str = "local"  # local | oidc | none
    api_token: str = ""  # bootstrap token; prefer `ledger token new`
    oidc_issuer: str = ""
    oidc_client_id: str = ""
    oidc_client_secret: str = ""
    oidc_scopes: str = "openid profile email"
    oidc_group: str = ""
    oidc_groups_claim: str = "groups"
    session_secret: str = ""  # empty: one is generated and kept in the database
    session_hours: int = 12
    login_attempts: int = 5  # failed logins per address before it has to wait
    writes_per_hour: int = 30
    events_per_hour: int = 2000

    # ---- tickets and text -----------------------------------------------------------------
    tracker_id_pattern: str = r"^[A-Z][A-Z0-9]{1,9}-\d{1,6}$"
    task_states: list[str] = [
        "todo",
        "started",
        "in progress",
        "blocked",
        "in review",
        "needs re-approval",
        "waiting on PR",
        "approved",
        "merged into parent",
        "done",
    ]
    next_step_max: int = 140
    decision_max: int = 140
    question_max: int = 300
    title_max: int = 80
    standup_part_max: int = 2000
    references_only: bool = True
    free_text_allowed: list[str] = ["standup_notes", "decisions", "questions", "updates"]
    update_max: int = 200  # a handoff's one-sentence update
    sensitive_patterns: dict[str, str] = {}
    backfill_days: int = 60

    # ---- time ---------------------------------------------------------------------------
    idle_minutes: int = 20
    # The longest one reply counts, from its prompt.
    max_reply_minutes: int = 90
    round_minutes: int = 15
    # How a day rounds to round_minutes: "nearest" (the day's total to the nearest step, shared
    # out by largest remainder: fair, no lean), "up", "down", or "each" (every row on its own).
    round_mode: str = "nearest"
    # Carry each day's rounding leftover to the next, within a Monday-to-Sunday week, so the week
    # stays within one step of the exact time. Days already entered stay as entered.
    round_carry: bool = False
    drop_under_half: bool = True
    join_gap_minutes: int = 15
    possible_gap_minutes: int = 60  # quick prompts this close together: possible time; 0: off
    # Replies with no prompt for longer than this: flagged, and not counted until kept; 0: off.
    unattended_minutes: int = 0
    # Computed time takes the ticket the session's prompts named, else the branch's. Off: the
    # branch's ticket, and a row whose prompts named others says so.
    ticket_from_prompts: bool = False
    # Days with time not yet entered into a client's time tracker, this many days back from
    # yesterday: listed under Needs you and in `time_week`. 0: off (the Week page still shows
    # its own week's).
    unentered_days: int = 0
    time_tracker: str = ""  # the time tracker's name (e.g. Toggl, Harvest); per client on the board

    # ---- standups -----------------------------------------------------------------------
    standup_cutoff: str = "10:30"
    standup_weekdays: list[str] = ["mon", "tue", "wed", "thu", "fri"]
    standup_wins: int = 3
    standup_yesterday: int = 3
    standup_today: int = 3
    title_words: int = 7

    # ---- the activity hook --------------------------------------------------------------
    # Claude Code's token file (Codex always uses its own, $CODEX_HOME/ledger-token).
    client_token_file: str = ""  # empty: $CLAUDE_CONFIG_DIR/ledger-token, else ~/.ledger-token

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        sources: list[PydanticBaseSettingsSource] = [init_settings, env_settings]
        path = config_path()
        if path is not None:
            sources.append(TomlConfigSettingsSource(settings_cls, toml_file=path))
        return tuple(sources)

    # ---- derived ------------------------------------------------------------------------
    def weekday_numbers(self) -> set[int]:
        names = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
        return {names.index(d.strip().lower()[:3]) for d in self.standup_weekdays}

    def free_text(self, kind: str) -> bool:
        """Whether a free-text record of this kind may be stored."""
        return not self.references_only or kind in self.free_text_allowed


@lru_cache(maxsize=1)
def settings() -> Settings:
    return Settings()


def reset() -> None:
    settings.cache_clear()


# ---- the Settings page ------------------------------------------------------------------

SECRET_FIELDS = {"api_token", "oidc_client_secret", "session_secret"}


def mask(name: str, value: Any) -> str:
    """A setting as the board shows it: secrets masked, a database password hidden."""
    if name in SECRET_FIELDS:
        return "********" if value else "(not set)"
    if name == "database_url" and value:
        from sqlalchemy.engine import make_url

        try:
            return make_url(str(value)).render_as_string(hide_password=True)
        except Exception:
            return "********"
    if isinstance(value, list):
        return ", ".join(str(v) for v in value) or "(none)"
    if isinstance(value, dict):
        return ", ".join(f"{k}" for k in value) or "(none)"
    if value == "":
        return "(not set)"
    return str(value)


def source(name: str) -> str:
    """Where a setting's value comes from: environment, ledger.toml or default."""
    if f"{ENV_PREFIX}{name.upper()}" in {k.upper() for k in os.environ}:
        return "environment"
    path = config_path()
    if path is not None and path.exists():
        with path.open("rb") as f:
            if name in tomllib.load(f):
                return "ledger.toml"
    return "default"


def effective(s: Settings | None = None) -> list[dict]:
    """Every setting: its shown value and where it came from (default, ledger.toml, environment)."""
    s = s or settings()
    path = config_path()
    from_file: dict = {}
    if path is not None and path.exists():
        with path.open("rb") as f:
            from_file = tomllib.load(f)
    env = {k.upper() for k in os.environ}
    out = []
    for name in type(s).model_fields:
        if f"{ENV_PREFIX}{name.upper()}" in env:
            source = "environment"
        elif name in from_file:
            source = "ledger.toml"
        else:
            source = "default"
        out.append({"name": name, "value": mask(name, getattr(s, name)), "source": source})
    return out
