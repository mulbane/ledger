"""Pure functions: what counts as a ticket, what text is refused, and how activity becomes time.

No database and no settings lookups here: callers pass the values in. Everything is tested in
`tests/test_rules.py` and `tests/test_time_rules.py`.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import pairwise

# ---- tickets and states -----------------------------------------------------------------

#: A tracker ticket, e.g. ABC-123. References only: the ticket's detail stays in the tracker.
TRACKER_ID = re.compile(r"^[A-Z][A-Z0-9]{1,9}-\d{1,6}$")
TASK_STATES = (
    "todo",
    "started",
    "in progress",
    "blocked",
    "in review",
    "approved",
    "merged into parent",
    "done",
)
#: A ticket whose PR was merged into another ticket's branch (a stack): it's done when that one is.
MERGED_INTO_PARENT = "merged into parent"

#: What must never be stored, as (rule, pattern). Plain code, no model.
SENSITIVE: tuple[tuple[str, re.Pattern], ...] = (
    ("an AWS access key ID", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("a private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    (
        "a token",
        re.compile(
            r"(?:\bghp_|\bgho_|\bghu_|\bghs_|\bgithub_pat_|\bglpat-|\bxox[abprs]-|\bsk-ant-"
            r"|\bsk-[A-Za-z0-9]{16}|\blin_api_)[A-Za-z0-9_-]{8,}"
        ),
    ),
    ("a JSON web token", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}")),
    ("a 12-digit account number", re.compile(r"(?<![\d.-])\d{12}(?![\d.-])")),
    ("an ARN", re.compile(r"\barn:", re.IGNORECASE)),
)


def sensitive(text: str | None, extra: tuple[tuple[str, re.Pattern], ...] = ()) -> str | None:
    """The rule a piece of text breaks, or None. Never returns the text itself."""
    if not text:
        return None
    for rule, pattern in SENSITIVE + tuple(extra):
        if pattern.search(text):
            return rule
    return None


# ---- time per ticket --------------------------------------------------------------------

#: A ticket in a branch name, any case: feature/abc-42-new-invoices -> ABC-42.
BRANCH_TICKET = re.compile(r"(?<![A-Za-z0-9])([A-Za-z][A-Za-z0-9]{1,9})-(\d{1,6})(?!\d)")
IDLE = timedelta(minutes=20)


def ticket_in_branch(branch: str | None) -> str | None:
    for m in BRANCH_TICKET.finditer(branch or ""):
        letters = m.group(1)
        if any(c.isalpha() for c in letters) and not letters.isdigit():
            return f"{letters.upper()}-{int(m.group(2))}"
    return None


@dataclass
class Block:
    key: tuple  # (project_id, tracker_id)
    start: datetime
    end: datetime

    @property
    def minutes(self) -> float:
        return (self.end - self.start).total_seconds() / 60


MAX_REPLY = timedelta(minutes=90)


def work_from_commits(
    times: list[datetime],
    gap: timedelta = timedelta(hours=2),
    lead: timedelta = timedelta(minutes=30),
) -> list[tuple[datetime, datetime, int]]:
    """Estimated stretches of work from commit times: commits less than `gap` apart are one
    stretch, which starts `lead` before its first commit (the work before that commit) and ends
    at its last. Returns (start, end, commits). An estimate, never tracked time."""
    out: list[list] = []
    for t in sorted(times):
        if out and t - out[-1][1] < gap:
            out[-1][1] = t
            out[-1][2] += 1
        else:
            out.append([t - lead, t, 1])
    return [(s, e, n) for s, e, n in out]


def time_blocks(
    events,
    day_start: datetime,
    day_end: datetime,
    idle: timedelta = IDLE,
    max_reply: timedelta = MAX_REPLY,
):
    """Activity into time, by fixed rules. Each minute belongs to the latest prompt's
    (project, ticket); a reply extends the block but never changes it, however long the session
    worked on it, up to `max_reply` after the prompt (a turn left waiting overnight, say on a
    permission prompt, isn't a day's work); a gap longer than `idle` after a reply ends the
    block at that reply. Blocks are clipped to [day_start, day_end).

    `events`: (at, kind, key) or (at, kind, key, session) in any order, kind "prompt" or "stop".
    Each session's events make blocks on their own, so one session's quick turn doesn't end
    another's long reply (#101). Where sessions' blocks overlap, each minute goes to the one
    whose latest prompt is latest, so it counts once; a gap of at most `idle` between two
    sessions' blocks counts, as the time up to a switch does within one."""
    by_session: dict = {}
    for e in events:
        by_session.setdefault(e[3] if len(e) > 3 else None, []).append(e[:3])
    if len(by_session) > 1:
        out = _across_sessions(by_session, idle, max_reply)
    else:
        out = [b for b, _ in _session_blocks(next(iter(by_session.values()), []), idle, max_reply)]
    clipped = []
    for b in out:
        s, e = max(b.start, day_start), min(b.end, day_end)
        if e > s:
            clipped.append(Block(b.key, s, e))
    return clipped


def _session_blocks(events, idle: timedelta, max_reply: timedelta) -> list[tuple[Block, list]]:
    """One session's blocks, unclipped, each with the times of its prompts."""
    out: list[tuple[Block, list]] = []
    cur: Block | None = None
    prompts: list = []
    key = None
    waiting = False  # a prompt is out and its reply hasn't finished: that's work, not idle
    asked = None  # when that prompt was sent
    # A reply and the next prompt at the same instant: the reply finishes first, whatever order
    # the database returned them in.
    for at, kind, k in sorted(events, key=lambda e: (e[0], e[1] != "stop")):
        if kind == "prompt":
            if cur and (at - cur.end > idle or k != cur.key):
                if at - cur.end <= idle:
                    cur.end = at  # switching straight to other work: the time up to it counts
                out.append((cur, prompts))
                cur = None
            key = k
            if cur is None:
                cur, prompts = Block(key, at, at), [at]
            else:
                cur.end = at
                prompts.append(at)
            waiting, asked = True, at
        else:  # a reply finishing: extends the block it belongs to, however long it took
            if cur and waiting and at - asked > max_reply:
                cur.end = max(cur.end, asked + max_reply)
                out.append((cur, prompts))
                cur = None
            elif cur and (waiting or at - cur.end <= idle):
                cur.end = at
            elif cur:
                out.append((cur, prompts))
                cur = None
            waiting = False
    if cur:
        out.append((cur, prompts))
    return out


def _across_sessions(by_session: dict, idle: timedelta, max_reply: timedelta) -> list[Block]:
    """Several sessions' blocks as one timeline: each minute once, to the block whose latest
    prompt is latest; a gap of at most `idle` between different sessions' blocks counts."""
    pieces = [
        (b, ps, str(sid))
        for sid, evs in by_session.items()
        for b, ps in _session_blocks(evs, idle, max_reply)
    ]
    edges = sorted({t for b, ps, _ in pieces for t in (b.start, b.end, *ps)})
    spans: list[list] = []  # [key, start, end, session]
    for a, z in pairwise(edges):
        live = [
            (max(p for p in ps if p <= a), sid, b.key)
            for b, ps, sid in pieces
            if b.start <= a and z <= b.end
        ]
        if not live:
            continue
        _, sid, key = max(live, key=lambda x: (x[0], x[1]))
        if spans and spans[-1][0] == key and spans[-1][2] == a:
            spans[-1][2], spans[-1][3] = z, sid
        else:
            spans.append([key, a, z, sid])
    # A prompt nothing answered is a block of no length: it still counts toward a switch, so the
    # time from it to another session's next prompt within `idle` counts, as it did in one.
    for b, _, sid in pieces:
        if b.start == b.end and not any(x[1] <= b.start < x[2] for x in spans):
            spans.append([b.key, b.start, b.end, sid])
    spans.sort(key=lambda x: (x[1], x[2]))
    out: list[Block] = []
    last_sid = None
    for key, a, z, sid in spans:
        if out and last_sid != sid and timedelta(0) <= a - out[-1].end <= idle:
            out[-1].end = a  # switching sessions: the time up to the next one counts
        if out and out[-1].key == key and out[-1].end >= a:
            out[-1].end = max(out[-1].end, z)
        else:
            out.append(Block(key, a, z))
        last_sid = sid
    return [b for b in out if b.end > b.start]


def unattended(events, blocks, after: timedelta) -> list[Block]:
    """The parts of counted `blocks` more than `after` past their latest prompt: replies kept
    finishing (a long task, a loop of tool calls) with nobody asking anything. The first `after`
    minutes of each prompt count as attended. `events`: (at, kind, key), as for time_blocks."""
    out: list[Block] = []
    for b in blocks:
        asked = sorted(at for at, kind, k in events if kind == "prompt" and k == b.key)
        # The prompt that started the block may be before the day did (the block is clipped).
        marks = [t for t in asked if b.start < t < b.end]
        first = max((t for t in asked if t <= b.start), default=b.start)
        for a, z in zip([first, *marks], [*marks, b.end], strict=True):
            s = max(a + after, b.start)
            if z > s:
                out.append(Block(b.key, s, z))
    return out


def subtract(blocks, taken):
    """Blocks minus the [start, end) intervals in `taken` (hand-entered time wins)."""
    out = []
    for b in blocks:
        pieces = [(b.start, b.end)]
        for ts, te in taken:
            nxt = []
            for s, e in pieces:
                if te <= s or ts >= e:
                    nxt.append((s, e))
                    continue
                if s < ts:
                    nxt.append((s, ts))
                if te < e:
                    nxt.append((te, e))
            pieces = nxt
        out += [Block(b.key, s, e) for s, e in pieces if e > s]
    return out


def tidy(blocks, *, drop_under: float = 1, fold_under: float = 5):
    """Make a day's computed blocks readable. Drops blocks under `drop_under` minutes; folds a
    block under `fold_under` minutes that sits between two blocks of the same ticket into them;
    joins blocks of the same ticket that touch."""
    bs = sorted((b for b in blocks if b.minutes >= drop_under), key=lambda b: b.start)
    changed = True
    while changed:
        changed = False
        for i in range(1, len(bs) - 1):
            a, mid, c = bs[i - 1], bs[i], bs[i + 1]
            if (
                mid.minutes < fold_under
                and a.key == c.key != mid.key
                and mid.start - a.end <= timedelta(minutes=1)
                and c.start - mid.end <= timedelta(minutes=1)
            ):
                bs[i - 1 : i + 2] = [Block(a.key, a.start, c.end)]
                changed = True
                break
    out: list[Block] = []
    for b in bs:
        if out and out[-1].key == b.key and b.start - out[-1].end <= timedelta(minutes=1):
            out[-1] = Block(b.key, out[-1].start, max(out[-1].end, b.end))
        else:
            out.append(b)
    return out


QUARTER = 15


def snap(when: datetime, step: int = QUARTER) -> datetime:
    """To the nearest `step` minutes (half-way rounds up), on the hour's grid."""
    base = when.replace(minute=0, second=0, microsecond=0)
    mins = (when - base).total_seconds() / 60
    return base + timedelta(minutes=int((mins + step / 2) // step) * step)


#: Branches with no ticket that are worth naming. Any other branch without a ticket is
#: "another branch": its name can say what the work is, and only references are kept.
BASE_BRANCHES = ("main", "master", "dev", "develop", "development", "staging", "trunk", "HEAD")


def branch_label(branch: str | None, ignore_ticket: bool = False) -> str | None:
    """What may be kept about a branch with no ticket in it; None when it has a ticket (unless
    `ignore_ticket`: what looked like one isn't, e.g. a key the client doesn't use)."""
    b = (branch or "").strip()
    if not b or (not ignore_ticket and ticket_in_branch(b)):
        return None
    return b if b in BASE_BRANCHES else "another branch"


def possible_time(
    events,
    counted,
    day_start: datetime,
    day_end: datetime,
    *,
    max_gap: timedelta,
    step: int = QUARTER,
) -> list[dict]:
    """Time that may have been work but wasn't counted: quick prompts with long gaps between
    them (reading, testing, reviewing while the session waits) fall below what's billed.

    A stretch is a run of events for one (project, ticket) with no gap longer than `max_gap`,
    lasting at least one step. Whatever part of it isn't already `counted` ([(start, end)]),
    snapped out to whole steps and at least one step long, is possible time. `events`:
    (at, kind, key). Returns [{start, end, key, prompts}]; nothing is billed until it's kept."""
    q = timedelta(minutes=step)
    stretches: list[dict] = []
    for at, kind, key in sorted(events, key=lambda e: e[0]):
        cur = stretches[-1] if stretches else None
        if cur and cur["key"] == key and at - cur["end"] <= max_gap:
            cur["end"] = at
        else:
            cur = {"key": key, "start": at, "end": at, "prompts": 0}
            stretches.append(cur)
        cur["prompts"] += kind == "prompt"
    out = []
    for st in stretches:
        if st["end"] - st["start"] < q or not st["prompts"]:
            continue
        a, b = max(_floor(st["start"], step), day_start), min(day_end, _ceil(st["end"], step))
        for piece in subtract([Block(st["key"], a, b)], list(counted)):
            # Only whole steps not touching counted time: shrink inwards to step boundaries.
            s2, e2 = _ceil(piece.start, step), _floor(piece.end, step)
            if e2 - s2 >= q:
                out.append({"start": s2, "end": e2, "key": st["key"], "prompts": st["prompts"]})
    return out


def _floor(when: datetime, step: int = QUARTER) -> datetime:
    base = when.replace(minute=0, second=0, microsecond=0)
    return base + timedelta(minutes=int((when - base).total_seconds() // 60 // step) * step)


def _ceil(when: datetime, step: int = QUARTER) -> datetime:
    down = _floor(when, step)
    return down if down == when else down + timedelta(minutes=step)


def to_quarters(
    rows: list[dict],
    step: int = QUARTER,
    until: datetime | None = None,
    *,
    join_gap: int | None = None,
    drop_under_half: bool = True,
    keep_minutes: bool = False,
) -> list[dict]:
    """Billable time in whole steps (quarter hours by default): nobody bills 2 minutes.
    (`keep_minutes`: only join stretches, keeping their exact start, end and minutes worked.)

    1. Stretches of the same project, ticket and note less than `join_gap` minutes apart join.
    2. Each joined stretch's time worked (not the gaps) rounds to the nearest `step`; under half a
       step is dropped (or, with `drop_under_half` off, billed as one step).
    3. It's placed from its start snapped to the step, after the one before it, and never past
       `until` (the end of the day)."""
    gap = timedelta(minutes=step if join_gap is None else join_gap)

    def key(x):
        return (x["project"], x["tracker_id"], x.get("note"), x.get("kind"))

    runs: list[dict] = []
    for row in sorted(rows, key=lambda x: x["start"]):
        prev = runs[-1] if runs else None
        if prev and key(prev) == key(row) and row["start"] - prev["end"] < gap:
            prev["end"] = max(prev["end"], row["end"])
            prev["worked"] += row["minutes"]
        else:
            runs.append({**row, "worked": row["minutes"]})
    if keep_minutes:
        return [
            {**{k: v for k, v in r.items() if k != "worked"}, "minutes": r["worked"]} for r in runs
        ]
    out: list[dict] = []
    for run in runs:
        steps = int((run["worked"] + step / 2) // step)
        if steps == 0 and not drop_under_half and run["worked"] > 0:
            steps = 1
        if steps == 0:
            continue
        s = snap(run["start"], step)
        if until is not None:  # never past the end of the day
            s = min(s, until - timedelta(minutes=steps * step))
        if out and s < out[-1]["end"]:
            s = out[-1]["end"]
        e = s + timedelta(minutes=steps * step)
        item = {k: v for k, v in run.items() if k != "worked"}
        out.append({**item, "start": s, "end": e, "minutes": steps * step})
    if until is not None:
        # Pushed after an earlier stretch, one could still end past midnight. From the last
        # back, slide any stretch that ends too late earlier, keeping its length.
        limit = until
        for item in reversed(out):
            if item["end"] > limit:
                shift = item["end"] - limit
                item["start"], item["end"] = item["start"] - shift, limit
            limit = item["start"]
    return out


ROUND_MODES = ("nearest", "up", "down", "each")
ROUND_STEPS = (1, 2, 3, 5, 6, 10, 12, 15, 20, 30, 60)


def day_steps(minutes: float, step: int = QUARTER, mode: str = "nearest", carry: float = 0) -> int:
    """How many whole steps a day's `minutes` round to, in a mode that rounds the day's total
    ("nearest", "up", "down"), with `carry` minutes from earlier days."""
    how = {"up": math.ceil, "down": math.floor}.get(mode, lambda x: math.floor(x + 0.5))
    return max(0, how(round((minutes + carry) / step, 6)))


def round_day(
    rows: list[dict],
    step: int = QUARTER,
    mode: str = "nearest",
    until: datetime | None = None,
    *,
    join_gap: int | None = None,
    drop_under_half: bool = True,
    carry: float = 0,
) -> list[dict]:
    """A day's billable rows in whole `step`s, fairly.

    1. Stretches of the same project, ticket and note less than `join_gap` minutes apart join.
    2. The day's total: its exact minutes rounded to a whole step, to the nearest (`mode`
       "nearest": no lean either way), up or down.
    3. Those steps are shared out by largest remainder: each stretch gets its whole steps, and
       the ones left go to the stretches with the biggest leftover. So the rows add up to the
       rounded total, which stays within one step of the exact time, and short stretches don't
       each round up. A stretch left with no steps isn't billed; its minutes went to the others.
    Rows marked `exact` (copied from a time tracker) keep their own minutes and aren't counted
    in the rounding. Mode "each" is the old rule: each stretch to the nearest step on its own.
    `carry`: minutes left over from earlier days (exact minus billed; negative when they billed
    more), added before the day's total is rounded, so a week stays within one step."""
    if mode == "each":
        return to_quarters(rows, step, until, join_gap=join_gap, drop_under_half=drop_under_half)
    exact = [r for r in rows if r.get("exact")]
    joined = to_quarters(
        [r for r in rows if not r.get("exact")],
        1,
        None,
        join_gap=join_gap or step,
        drop_under_half=False,
        keep_minutes=True,
    )
    worked = [r["minutes"] / step for r in joined]
    target = day_steps(sum(r["minutes"] for r in joined), step, mode, carry) if joined else 0
    steps = [int(w) for w in worked]
    order = sorted(range(len(joined)), key=lambda i: (-(worked[i] - steps[i]), i))
    for i in order[: max(0, target - sum(steps))]:
        steps[i] += 1
    # Earlier days billed more than they worked: take steps back, smallest leftovers first.
    for i in reversed(order):
        if sum(steps) <= target:
            break
        if steps[i]:
            steps[i] -= 1
    # More owed than this day's stretches can hold whole: the biggest takes the rest.
    if joined and sum(steps) < target:
        steps[order[0]] += target - sum(steps)
    out: list[dict] = []
    for run, n in zip(joined, steps, strict=True):
        if n == 0:
            continue
        s = snap(run["start"], step)
        if until is not None:
            s = min(s, until - timedelta(minutes=n * step))
        if out and s < out[-1]["end"]:
            s = out[-1]["end"]
        out.append(
            {
                **run,
                # When the work really was: a billed row sits on whole steps, which may not be
                # where its minutes fell (4:50-5:05 is billed as 4:45-5:00).
                "worked_start": run["start"],
                "worked_end": run["end"],
                "start": s,
                "end": s + timedelta(minutes=n * step),
                "minutes": n * step,
            }
        )
    if until is not None:
        limit = until
        for item in reversed(out):
            if item["end"] > limit:
                shift = item["end"] - limit
                item["start"], item["end"] = item["start"] - shift, limit
            limit = item["start"]
    return sorted(out + [dict(r) for r in exact], key=lambda r: r["start"])


# ---- saying things aloud ----------------------------------------------------------------

_BREAK = re.compile(r"\s(?:(?:and|through|across|at|for the|so that)\b|\()")


# Words a shortened phrase mustn't end on: "List what's on staging but not in" says nothing.
_DANGLING = {
    "a",
    "an",
    "and",
    "at",
    "but",
    "by",
    "for",
    "from",
    "in",
    "into",
    "not",
    "of",
    "on",
    "or",
    "so",
    "than",
    "that",
    "the",
    "then",
    "to",
    "via",
    "with",
    "without",
}


def first_clause(text: str, limit: int = 110) -> str:
    """The first clause of a sentence, as a standup line says it: up to the first "; ", ". " or
    " — ", and if that's still long, up to the last ", " or " and " within `limit`. Not at a
    colon: what follows one is usually the point ("changed after review: the tech lead has to
    approve it again"). Never cut mid-phrase: a long clause with no break stays whole."""
    text = " ".join(text.split())
    for sep in ("; ", ". ", " — "):
        cut = text.find(sep)
        if cut >= 12:
            text = text[:cut]
            break
    if len(text) > limit:
        # The last break that starts within the limit.
        cut = max(text.rfind(", ", 0, limit + 2), text.rfind(" and ", 0, limit + 5))
        if cut >= 12:
            text = text[:cut]
    words = text.rstrip(" ,;:.").split()
    while len(words) > 3 and words[-1].lower() in _DANGLING:
        words.pop()
    return " ".join(words) + "."


def short_title(title: str | None, words: int = 7) -> str | None:
    """A title as it's said aloud: cut at a natural break ("... and check them", "... at x.y.z",
    "(...)") after the first few words, and at most `words` words."""
    if not title:
        return None
    m = _BREAK.search(title)
    if m and len(title[: m.start()].split()) >= 3:
        title = title[: m.start()]
    kept = title.split()
    cut = len(kept) > words
    kept = kept[:words]
    if cut:
        # Cut at the last comma or colon within the words kept, not mid-list:
        # "Prod login nodes: shared host keys, node" -> "Prod login nodes: shared host keys".
        breaks = [i for i, w in enumerate(kept[:-1], 1) if w.endswith((",", ";")) and i >= 3]
        if breaks:
            kept = kept[: breaks[-1]]
    while cut and len(kept) > 3 and kept[-1].lower() in _DANGLING:
        kept.pop()  # never end on "... but not in"
    return " ".join(kept).rstrip(",;:")


def about(minutes: float) -> str:
    """Time as it's said: "about 45 minutes", "about 3½ hours"."""
    if minutes < 60:
        return f"about {max(15, round(minutes / 15) * 15)} minutes"
    halves = round(minutes / 30) / 2
    whole = int(halves)
    return f"about {whole}{'½' if halves - whole else ''} hour{'s' if halves > 1 else ''}"


# Verbs a ticket title often starts with ("Enable SSH for admins"): said as what you were doing
# ("worked on enabling SSH for admins"), not "worked on enable".
_TITLE_VERBS = {
    "alert",
    "backfill",
    "cache",
    "deduplicate",
    "design",
    "draft",
    "export",
    "import",
    "load",
    "notify",
    "plan",
    "prepare",
    "publish",
    "push",
    "rebuild",
    "release",
    "restore",
    "retire",
    "scale",
    "schedule",
    "secure",
    "sync",
    "tighten",
    "tune",
    "add",
    "allow",
    "automate",
    "build",
    "change",
    "check",
    "clean",
    "configure",
    "connect",
    "create",
    "debug",
    "deploy",
    "document",
    "enable",
    "ensure",
    "expose",
    "fix",
    "get",
    "give",
    "handle",
    "implement",
    "improve",
    "install",
    "investigate",
    "keep",
    "let",
    "list",
    "make",
    "merge",
    "migrate",
    "move",
    "open",
    "prevent",
    "protect",
    "recreate",
    "refactor",
    "remove",
    "rename",
    "replace",
    "retry",
    "review",
    "rotate",
    "run",
    "send",
    "set",
    "ship",
    "show",
    "split",
    "stop",
    "support",
    "test",
    "track",
    "update",
    "upgrade",
    "use",
    "verify",
    "write",
}


def _ing(verb: str) -> str:
    if verb in ("set", "get", "let", "run", "stop", "ship", "split"):
        return verb + verb[-1] + "ing"
    if verb.endswith("ie"):
        return verb[:-2] + "ying"
    if verb.endswith("e") and not verb.endswith(("ee", "ye")):
        return verb[:-1] + "ing"
    return verb + "ing"


def as_doing(title: str) -> str:
    """A ticket title as what you were doing: "Enable SSH over SSM" -> "enabling SSH over SSM".
    A title that doesn't start with a verb stays as written ("Okta sync fills groups")."""
    if not title:
        return title
    first, _, rest = title.partition(" ")
    word = first.lower()
    plain = first[:1].isupper() and (len(first) == 1 or first[1:2].islower())
    if word in _TITLE_VERBS and plain:
        return _ing(word) + (" " + rest if rest else "")
    return title  # its first word may be a name ("Okta sync"): left as written


def with_names(text: str | None, people: dict[str, str]) -> str:
    """Roles in standup text shown with the person's name, when the user keeps a list for the
    client: "waits on the platform owner" -> "waits on the platform owner (Sam)". Longest role
    first, whole words, any case; a role already followed by "(" is left alone. The stored text
    keeps roles only."""
    out = text or ""
    for role in sorted(people, key=len, reverse=True):
        name = people[role]
        if not role or not name:
            continue
        pattern = re.compile(r"(?i)\b(" + re.escape(role) + r")\b(?!\s*\()")
        out = pattern.sub(lambda m, n=name: f"{m.group(1)} ({n})", out)
    return out
