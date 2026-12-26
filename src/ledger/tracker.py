"""Where each client's time goes (#15): any time tracker, not only Toggl.

Per client: the tracker's name (Toggl, Harvest, Jira Tempo, "the company timesheet"), where the
time goes in that tracker's own words (a workspace, an account, a URL), an optional mapping from
Ledger's project names to the tracker's, and how a row's description reads. Ledger never talks
to the tracker and never holds its credentials: a session enters the time, through the browser
or the tracker's API, using what `time_day` returns.
"""

from __future__ import annotations

import hashlib
import json

from sqlalchemy.orm import Session

from .config import settings
from .models import Meta
from .service import WriteRefused, check_text

DEFAULT_DESCRIPTION = "{ticket} {title}"
PLACEHOLDERS = ("{ticket}", "{title}", "{note}", "{project}")


def _key(client: str) -> str:
    digest = hashlib.sha1((client or "").strip().lower().encode()).hexdigest()[:16]
    return f"tracker:{digest}"


def default_name() -> str:
    """The instance's tracker for clients without one of their own (`time_tracker`)."""
    return (settings().time_tracker or "").strip()


def get(db: Session, client: str | None) -> dict:
    """A client's tracker: {name, where, projects, description}. An empty name means time isn't
    entered anywhere for this client."""
    from .service import meta_value

    value = meta_value(db, _key(client or "")) if client else None
    saved = json.loads(value) if value else {}
    return {
        # A name saved empty means not entered anywhere; only one never saved is the instance's.
        "name": (saved["name"] if "name" in saved else default_name()).strip(),
        "where": saved.get("where") or "",
        "projects": saved.get("projects") or {},
        "description": saved.get("description") or DEFAULT_DESCRIPTION,
        "round_minutes": int(saved.get("round_minutes") or settings().round_minutes),
        "round_mode": saved.get("round_mode") or settings().round_mode,
        # How time gets into the tracker: "hand" (you type it in, from the Time page's rows) or
        # "session" (a coding session enters it, through the browser or the tracker's API).
        "entry": saved.get("entry") or "hand",
        "round_carry": bool(saved["round_carry"])
        if saved.get("round_carry") is not None
        else settings().round_carry,
    }


def save(
    db: Session,
    client: str,
    *,
    name: str | None = None,
    where: str | None = None,
    projects: dict[str, str] | None = None,
    description: str | None = None,
    round_minutes: int | None = None,
    round_mode: str | None = None,
    round_carry: bool | None = None,
    entry: str | None = None,
) -> dict:
    """Change a client's tracker; None leaves a field as it is, "" clears it. `round_minutes`
    and `round_mode` say how its time rounds (0 or "" back to the instance's)."""
    from .rules import ROUND_MODES, ROUND_STEPS

    current = {**get(db, client)}
    row = db.get(Meta, _key(client))
    saved = json.loads(row.value) if row else {}
    for field, value, limit in (
        ("name", name, 60),
        ("where", where, 200),
        ("description", description, 100),
    ):
        if value is None:
            continue
        value = " ".join(value.split())
        if value:
            check_text(field, value, limit=limit)
        saved[field] = value
    if description and not any(p in description for p in PLACEHOLDERS):
        raise WriteRefused("The description needs at least one of " + ", ".join(PLACEHOLDERS) + ".")
    if projects is not None:
        clean = {}
        for k, v in projects.items():
            k, v = " ".join(k.split()), " ".join(v.split())
            if k and v:
                check_text("project", v, limit=100)
                clean[k] = v
        saved["projects"] = clean
    if round_minutes is not None:
        if round_minutes and round_minutes not in ROUND_STEPS:
            raise WriteRefused("Round to one of " + ", ".join(map(str, ROUND_STEPS)) + " minutes.")
        saved["round_minutes"] = round_minutes or None
    if round_mode is not None:
        if round_mode and round_mode not in ROUND_MODES:
            raise WriteRefused("Rounding is one of " + ", ".join(ROUND_MODES) + ".")
        saved["round_mode"] = round_mode or None
    if round_carry is not None:
        saved["round_carry"] = round_carry
    if entry is not None:
        if entry not in ("hand", "session"):
            raise WriteRefused('How time is entered: "hand" or "session".')
        saved["entry"] = entry
    saved["client"] = client
    value = json.dumps(saved)
    if row is None:
        db.add(Meta(key=_key(client), value=value))
    else:
        row.value = value
    _ = current
    return get(db, client)


def describe(
    tracker: dict, *, ticket: str | None, title: str | None, note: str | None, project: str
) -> str:
    """A row's description in the client's format, e.g. "ACME-42 Retry webhooks"."""
    text = tracker["description"]
    for k, v in (
        ("{ticket}", ticket or ""),
        ("{title}", title or ""),
        ("{note}", note or ""),
        ("{project}", project),
    ):
        text = text.replace(k, v)
    text = " ".join(text.split())
    return text or (note or ticket or project)


def parse_mapping(text: str) -> dict[str, str]:
    """`ledger project = tracker project` lines (or comma-separated pairs) into a mapping."""
    out = {}
    for part in text.replace("\n", ",").split(","):
        if "=" in part:
            k, v = part.split("=", 1)
            if k.strip() and v.strip():
                out[k.strip()] = v.strip()
    return out
