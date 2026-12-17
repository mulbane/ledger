"""Tokens per client, project and ticket, and what they cost.

The importer that already reads session transcripts for time also reads each reply's token
counts (Claude Code's `message.usage`, Codex's `token_count` totals) and sends them here: the
counts, the model and the reply's id, never anything said. Each reply is matched to a project
by its folder and to a ticket by its branch, exactly as activity is, so a folder assigned later
moves its tokens with its time.

Cost is shown two ways, both worked out when asked, so a price change applies to the past too:

- **At API prices:** each reply priced at the published per-million rates for its model (a
  table Ledger starts with, which you edit when prices change). On a subscription this is "what
  it would have cost", not what you paid.
- **Share of your subscription:** what you pay per month, split across everything you did that
  month in proportion to its API-price cost. This is what each client actually costs you.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .models import Project, TokenUse
from .rules import ticket_in_branch
from .service import WriteRefused, _meta_json, _set_meta_json, branch_tickets, check_cap, log

BATCH_MAX = 5000
PRICES_KEY = "token_prices"
SUBSCRIPTION_KEY = "subscription"
TOOLS = ("claude", "codex")
#: The rates a reply's counts are priced at, per million tokens, in this order.
RATES = ("input", "cache_write_5m", "cache_write_1h", "cache_read", "output")
COUNTS = RATES

#: Published API prices in USD per million tokens, as of Dec 17, 2026
#: (https://platform.claude.com/docs/en/about-claude/pricing). Keyed by model id; a reply's
#: model matches the longest key it equals or starts with followed by "-" (so dated ids match).
#: `fast`: the multiplier for fast mode, which applies on top of every rate. `over`: a second
#: set of rates for requests whose prompt (all input, cached or not) is over that many tokens.
DEFAULT_PRICES: dict[str, dict] = {
    "claude-fable-5-2": {"rates": [8, 10, 16, 0.20, 40], "fast": 2},
    "claude-mythos-5-2": {"rates": [8, 10, 16, 0.20, 40], "fast": 2},
    "claude-fable-5-1": {"rates": [10, 12.5, 20, 0.25, 50]},
    "claude-mythos-5-1": {"rates": [10, 12.5, 20, 0.25, 50]},
    "claude-fable-5": {"rates": [10, 12.5, 20, 1, 50]},
    "claude-mythos-5": {"rates": [10, 12.5, 20, 1, 50]},
    "claude-opus-5-5": {"rates": [4, 5, 8, 0.20, 20], "fast": 2},
    "claude-opus-5": {"rates": [5, 6.25, 10, 0.50, 25], "fast": 2},
    "claude-opus-4-8": {"rates": [5, 6.25, 10, 0.50, 25]},
    "claude-opus-4-7": {"rates": [5, 6.25, 10, 0.50, 25]},
    "claude-opus-4-6": {"rates": [5, 6.25, 10, 0.50, 25]},
    "claude-opus-4-5": {"rates": [5, 6.25, 10, 0.50, 25]},
    "claude-opus-4-1": {"rates": [15, 18.75, 30, 1.50, 75]},
    "claude-opus-4": {"rates": [15, 18.75, 30, 1.50, 75]},
    "claude-sonnet-5-5": {"rates": [2, 2.5, 4, 0.10, 10]},
    "claude-sonnet-5": {"rates": [2, 2.5, 4, 0.20, 10]},
    "claude-sonnet-4-6": {"rates": [3, 3.75, 6, 0.30, 15]},
    "claude-sonnet-4-5": {"rates": [3, 3.75, 6, 0.30, 15]},
    "claude-sonnet-4": {"rates": [3, 3.75, 6, 0.30, 15]},
    "claude-haiku-5-5": {
        "rates": [0.10, 0.125, 0.20, 0.01, 0.50],
        "over": {"tokens": 100_000, "rates": [0.50, 0.625, 1, 0.05, 2.50]},
    },
    "claude-haiku-4-5": {"rates": [1, 1.25, 2, 0.10, 5]},
}


# ---- recording ---------------------------------------------------------------------------------


def _project_for(db: Session, folder: str) -> Project | None:
    from .timetrack import _project_for as match

    return match(db, folder)


def _count(v) -> int:
    try:
        n = int(v)
    except (TypeError, ValueError):
        raise WriteRefused("Token counts are whole numbers.") from None
    if n < 0 or n > 50_000_000:
        raise WriteRefused("A token count is out of range.")
    return n


def record_batch(db: Session, records: list[dict]) -> dict:
    """Replies' token counts from the importer. One already recorded (same key) is skipped, so
    importing a session again, or its subagents', changes nothing. Any age is accepted (they're
    only counts), but nothing from the future. Like activity, this isn't a session's write: it
    doesn't use up the hourly limit and isn't in the write log."""
    if len(records) > BATCH_MAX:
        raise WriteRefused(f"At most {BATCH_MAX} records per batch.")
    now = datetime.now(UTC)
    keys = [str(r.get("key") or "")[:200] for r in records]
    have = set()
    for i in range(0, len(keys), 500):
        have |= set(db.scalars(select(TokenUse.key).where(TokenUse.key.in_(keys[i : i + 500]))))
    folders: dict[str, Project | None] = {}
    added = skipped = 0
    for r, key in zip(records, keys, strict=True):
        try:
            if not key or key in have:
                raise WriteRefused("no key, or already recorded")
            tool = str(r.get("tool") or "")
            if tool not in TOOLS:
                raise WriteRefused(f"tool must be one of {', '.join(TOOLS)}")
            at = datetime.fromisoformat(str(r.get("at", "")).replace("Z", "+00:00"))
            if at.tzinfo is None or at > now + timedelta(minutes=5):
                raise WriteRefused("bad time")
            folder = str(r.get("dir") or "").strip()[:200]
            sid = str(r.get("session_id") or "").strip()[:100]
            model = str(r.get("model") or "").strip()[:80]
            if not folder or not sid or not model:
                raise WriteRefused("dir, session_id and model are required")
            counts = {c: _count(r.get(c, 0)) for c in COUNTS}
        except (WriteRefused, ValueError):
            skipped += 1
            continue
        if not any(counts.values()):
            skipped += 1
            continue
        if folder.lower() not in folders:
            folders[folder.lower()] = _project_for(db, folder)
        p = folders[folder.lower()]
        tid = ticket_in_branch(str(r.get("branch") or ""))
        if tid and p and not branch_tickets(db, p.client):
            tid = None
        db.add(
            TokenUse(
                key=key,
                at=at,
                tool=tool,
                session_id=sid,
                model=model,
                fast=bool(r.get("fast")),
                dir=folder,
                project_id=p.id if p else None,
                tracker_id=tid,
                **counts,
            )
        )
        have.add(key)
        added += 1
    db.commit()
    return {"added": added, "skipped": skipped}


def claim(db: Session, folders: list[str], project_id: int) -> int:
    """Tokens from these folders that matched no project move to it (a folder assigned later, or
    a project that now lists it), as their time does."""
    from sqlalchemy import update

    if not folders:
        return 0
    r = db.execute(
        update(TokenUse)
        .where(
            TokenUse.project_id.is_(None),
            func.lower(TokenUse.dir).in_([f.lower() for f in folders]),
        )
        .values(project_id=project_id)
        .execution_options(synchronize_session=False)
    )
    return r.rowcount or 0


# ---- prices ------------------------------------------------------------------------------------


def prices(db: Session) -> dict[str, dict]:
    """The price table in use: what you saved in Settings, else the published prices above."""
    saved = _meta_json(db, PRICES_KEY)
    return saved.get("models") if isinstance(saved.get("models"), dict) else DEFAULT_PRICES


def prices_saved(db: Session) -> bool:
    return bool(_meta_json(db, PRICES_KEY).get("models"))


def _num(text: str) -> float:
    try:
        n = float(text.strip().lstrip("$"))
    except ValueError:
        raise WriteRefused(f"{text.strip()!r} isn't a price.") from None
    if n < 0 or n > 10_000:
        raise WriteRefused(f"{text.strip()!r} is out of range.")
    return n


def _rates(text: str) -> list[float]:
    parts = [p for p in text.split(",") if p.strip()]
    if len(parts) != len(RATES):
        raise WriteRefused(
            "Five prices per model, per million tokens: input, 5-minute cache write, 1-hour cache "
            f"write, cache read, output ({text.strip()!r})."
        )
    return [_num(p) for p in parts]


def prices_text(table: dict[str, dict]) -> str:
    """The table as you edit it, one model per line:
    `model: input, 5m write, 1h write, cache read, output | fast x2 | over 100000: …`."""

    def fmt(rates):
        return ", ".join(f"{r:g}" for r in rates)

    lines = []
    for model, p in table.items():
        line = f"{model}: {fmt(p['rates'])}"
        if p.get("fast"):
            line += f" | fast x{p['fast']:g}"
        if p.get("over"):
            line += f" | over {p['over']['tokens']}: {fmt(p['over']['rates'])}"
        lines.append(line)
    return "\n".join(lines)


def parse_prices(text: str) -> dict[str, dict]:
    table: dict[str, dict] = {}
    for line in (text or "").splitlines():
        if not line.strip():
            continue
        head, *extras = line.split("|")
        model, sep, rates = head.partition(":")
        model = model.strip().lower()
        if not sep or not re.fullmatch(r"[a-z0-9][a-z0-9.\-_/]{0,79}", model):
            raise WriteRefused(f"Each line reads model: input, …, output ({line.strip()!r}).")
        p: dict = {"rates": _rates(rates)}
        for extra in extras:
            e = extra.strip().lower()
            if m := re.fullmatch(r"fast\s*x\s*([\d.]+)", e):
                p["fast"] = _num(m[1])
            elif m := re.fullmatch(r"over\s+(\d+)\s*:\s*(.+)", e):
                p["over"] = {"tokens": int(m[1]), "rates": _rates(m[2])}
            else:
                raise WriteRefused(f"{extra.strip()!r}: use 'fast x2' or 'over 100000: …'.")
        table[model] = p
    return table


def set_prices(db: Session, text: str, *, source: str) -> int:
    """Your price table; blank goes back to the published prices Ledger came with."""
    check_cap(db, source)
    table = parse_prices(text)
    _set_meta_json(db, PRICES_KEY, {"models": table} if table else {})
    log(db, source, "token prices", None, f"{len(table) or 'published'} models")
    db.commit()
    return len(table)


def price_for(table: dict[str, dict], model: str) -> dict | None:
    m = model.lower()
    best = None
    for key in table:
        if (m == key or m.startswith(key + "-")) and (best is None or len(key) > len(best)):
            best = key
    return table[best] if best else None


def cost(row, table: dict[str, dict]) -> float | None:
    """One reply at API prices in USD, or None when its model has no price."""
    p = price_for(table, row.model)
    if p is None:
        return None
    rates = p["rates"]
    counts = [getattr(row, c) for c in COUNTS]
    over = p.get("over")
    if over and sum(counts[:4]) > over["tokens"]:
        rates = over["rates"]
    total = sum(n * r for n, r in zip(counts, rates, strict=True)) / 1_000_000
    if row.fast and p.get("fast"):
        total *= p["fast"]
    return total


# ---- subscription ------------------------------------------------------------------------------


def subscription(db: Session) -> list[dict]:
    """What you pay per month, from a month on: [{"from": "2026-11", "usd": 200.0}], oldest
    first. Empty when you haven't said."""
    rows = _meta_json(db, SUBSCRIPTION_KEY).get("plans") or []
    return sorted(rows, key=lambda r: r["from"])


def subscription_text(db: Session) -> str:
    return "\n".join(f"{r['from']}: {r['usd']:g}" for r in subscription(db))


def set_subscription(db: Session, text: str, *, source: str) -> int:
    """One line per change: `2026-11: 200` (from that month on, USD a month). Blank to clear."""
    check_cap(db, source)
    plans = []
    for line in (text or "").splitlines():
        if not line.strip():
            continue
        month, sep, amount = line.partition(":")
        month = month.strip()
        if not sep or not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month):
            raise WriteRefused(f"Each line reads YYYY-MM: amount, e.g. 2026-11: 200 ({line!r}).")
        plans.append({"from": month, "usd": _num(amount)})
    _set_meta_json(db, SUBSCRIPTION_KEY, {"plans": plans} if plans else {})
    log(db, source, "subscription", None, f"{len(plans)} lines")
    db.commit()
    return len(plans)


def fee_for(plans: list[dict], month: str) -> float | None:
    fee = None
    for p in plans:
        if p["from"] <= month:
            fee = p["usd"]
    return fee


# ---- reading -----------------------------------------------------------------------------------


def _month(at: datetime, tz) -> str:
    return at.astimezone(tz).strftime("%Y-%m")


def summary(db: Session, client: str | None, start: date, end: date) -> dict:
    """Tokens from `start` to `end` (inclusive, local days) for a client (its sub-clients too;
    every client for ALL): per project and per model, at API prices, and each one's share of
    the subscription for the months it falls in.

    The share is worked out per month, over everything that month (every client, and folders
    no project claims), so a client's share doesn't depend on which range you look at."""
    from .timetrack import ALL, _tz, day_bounds, mine

    if end < start:
        raise WriteRefused("The end date is before the start date.")
    if (end - start).days > 731:
        raise WriteRefused("At most two years at a time.")
    tz = _tz()
    lo, hi = day_bounds(start)[0], day_bounds(end)[1]
    projects = {p.id: p for p in mine(db, client)}
    table = prices(db)
    plans = subscription(db)
    rows = list(db.scalars(select(TokenUse).where(TokenUse.at >= lo, TokenUse.at < hi)))
    if client != ALL:
        rows = [r for r in rows if r.project_id in projects]
    # The month's whole cost at API prices, over everything, for the subscription split.
    months = sorted({_month(r.at, tz) for r in rows})
    month_cost: dict[str, float] = {}
    for m in months:
        y, mo = int(m[:4]), int(m[5:])
        m_lo = day_bounds(date(y, mo, 1))[0]
        m_hi = day_bounds(date(y + (mo == 12), mo % 12 + 1, 1))[0]
        month_cost[m] = sum(
            c
            for r in db.scalars(select(TokenUse).where(TokenUse.at >= m_lo, TokenUse.at < m_hi))
            if (c := cost(r, table)) is not None
        )

    def blank():
        return {**dict.fromkeys(COUNTS, 0), "replies": 0, "api_usd": 0.0, "share_usd": 0.0}

    def add(acc, r, c):
        for k in COUNTS:
            acc[k] += getattr(r, k)
        acc["replies"] += 1
        if c is not None:
            acc["api_usd"] += c
            fee = fee_for(plans, _month(r.at, tz))
            total = month_cost.get(_month(r.at, tz)) or 0
            if fee is not None and total > 0:
                acc["share_usd"] += fee * c / total

    by_project: dict = {}
    by_model: dict = {}
    total = blank()
    unpriced: set[str] = set()
    for r in rows:
        c = cost(r, table)
        if c is None:
            unpriced.add(r.model)
        p = projects.get(r.project_id)
        name = p.name if p else f"not matched: {r.dir}"
        if name not in by_project:
            by_project[name] = {
                "project": name,
                "client": (p.client if p else None),
                "matched": p is not None,
                **blank(),
            }
        add(by_project[name], r, c)
        label = r.model + (" (fast)" if r.fast else "")
        add(by_model.setdefault(label, {"model": label, **blank()}), r, c)
        add(total, r, c)
    order = sorted(by_project.values(), key=lambda x: (not x["matched"], -x["api_usd"]))
    return {
        "start": start,
        "end": end,
        "projects": order,
        "models": sorted(by_model.values(), key=lambda x: -x["api_usd"]),
        "total": total,
        "unpriced": sorted(unpriced),
        "subscription": bool(plans),
        "months": {
            m: {"fee": fee_for(plans, m), "api_usd": round(month_cost[m], 2)} for m in months
        },
        "prices_saved": prices_saved(db),
    }


def by_ticket(db: Session, project_id: int, start: date, end: date) -> list[dict]:
    """One project's tokens per ticket in a range, at API prices, biggest first."""
    from .timetrack import day_bounds

    lo, hi = day_bounds(start)[0], day_bounds(end)[1]
    table = prices(db)
    out: dict = {}
    for r in db.scalars(
        select(TokenUse).where(
            TokenUse.project_id == project_id, TokenUse.at >= lo, TokenUse.at < hi
        )
    ):
        t = out.setdefault(
            r.tracker_id or "", {"ticket": r.tracker_id, "tokens": 0, "api_usd": 0.0}
        )
        t["tokens"] += sum(getattr(r, k) for k in COUNTS)
        t["api_usd"] += cost(r, table) or 0
    return sorted(out.values(), key=lambda x: -x["api_usd"])


def total_tokens(x: dict) -> int:
    return sum(x[k] for k in COUNTS)
