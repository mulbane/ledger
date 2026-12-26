"""The MCP server coding sessions use: briefs, handoffs, decisions, questions, standups, time.

HTTP behind a bearer token (mounted at /mcp by `ledger serve`, or alone with `ledger mcp`).
What a session can do is limited by which tools exist: there is no tool to add a project or to
change its client, folders, priority, status or rules.
"""

from __future__ import annotations

import json
from datetime import date as _date
from datetime import datetime
from zoneinfo import ZoneInfo

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from . import service, sessions, timetrack, tokens, work
from .config import settings
from .db import session
from .rules import with_names

READ = ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)
WRITE = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False
)
SOURCE = "mcp"


def _client_or_all(db, client: str) -> str:
    """A client named by a session, or every client together for "all" / "All clients"
    (reading time only; a day is entered one client at a time)."""
    if (client or "").strip().lower() in ("all", "all clients", timetrack.ALL.lower()):
        return timetrack.ALL
    return service.time_client(db, client)


def instructions() -> str:
    s = settings()
    blocker = (
        ", and `unblocks_when`, `meanwhile` and `ask` (what unblocks it, what's happening"
        " meanwhile, and what to ask for at standup)"
        if s.free_text("blockers")
        else ""
    )
    return f"""\
Ledger records where each piece of work stands, so the next session can pick it up. It keeps
references only: the ticket's detail lives in the tracker, which you read with your own tools.

At the start of a session, call `list_projects` and then `project_brief` for the project you're
in. It gives the client, priority, next step, standing rules and the open tickets with states.

For standup notes, call `standup` with the client: it gives the last working day's facts, the
previous notes, and `todays_notes`: Ledger's own draft for today (kept current until the morning
cutoff, then saved as the day's notes), or the notes already saved. Write Yesterday / Today /
Blockers with the tracker's ticket titles, show them to the user, and once they approve them,
save them with `save_standup`.

When the user decides something that has to go on the tracker, call `record_decision` in that
same turn, before drafting the post, and `mark_posted` once it's posted. Briefs and standups list
every decision not yet posted: post or settle those first.

Pass `session`, your own session id, whenever you record something (in Claude Code, run
`echo $CLAUDE_CODE_SESSION_ID` once), so what you did can be told from other sessions' work. The
moment you change something on production, or prepare a change that waits for a go-ahead, call
`record_change`. When the user wraps up and wants an update to paste, call `session_update`, write
it, show it, and save it with `save_session_update` once they approve.

Hand off with `record_handoff`: the ticket (`tracker_id`, like ABC-123), its state
({", ".join(s.task_states)}) and a next step of at most {s.next_step_max} characters. Nothing
else: no summaries, code, names of people, hosts, accounts or credentials. Anything that looks
like a key, token, account number or ARN is refused and nothing is saved. For a blocked ticket,
also pass `waiting_on` (a role, never a name) and `since` (when it started waiting){blocker}.
"""


def _dumps(obj) -> str:
    return json.dumps(obj, indent=1, default=str)


def _today() -> _date:
    return datetime.now(ZoneInfo(settings().timezone)).date()


def build(*, trusted: bool = False) -> MCPServer:
    server = MCPServer(
        name="ledger",
        title=f"{settings().title} work ledger",
        instructions=instructions(),
        log_level="WARNING",
    )

    def run(ctx: Context, fn) -> str:
        if not trusted and not tokens.valid(
            tokens.bearer((ctx.headers or {}).get("authorization"))
        ):
            raise ToolError("A valid bearer token is required.")
        try:
            with session() as db:
                return _dumps(fn(db))
        except (LookupError, ValueError, service.WriteRefused) as e:
            return _dumps({"error": str(e)})

    @server.tool(annotations=READ, structured_output=False)
    def whats_next(ctx: Context, limit: int = 3) -> str:
        """The projects to work on next, with each one's most urgent open ticket."""
        return run(ctx, lambda db: work.whats_next(db, limit))

    @server.tool(annotations=READ, structured_output=False)
    def list_projects(ctx: Context) -> str:
        """Every project, with its client and how many tickets are open."""
        return run(ctx, work.list_projects)

    @server.tool(annotations=READ, structured_output=False)
    def project_brief(ctx: Context, project: str) -> str:
        """Client, priority, next step, rules, and the open tickets with their latest state.
        `people`, when the client shares its people list: who holds each role, with their
        handles (github, linear…), so you can tell who a reviewer or commenter is."""

        def fn(db):
            b = work.brief(db, project)
            client = b.get("client")
            listed = service.people_for_sessions(db, client) if client else None
            if listed is not None:
                b["people"] = listed
            return b

        return run(ctx, fn)

    @server.tool(annotations=WRITE, structured_output=False)
    def propose_person(
        ctx: Context,
        client: str,
        role: str,
        name: str = "",
        handles: dict | None = None,
        note: str = "",
    ) -> str:
        """Suggest an entry for a client's people list: a role, the person's name, handles you
        saw on any service ({"github": "sam-k", "linear": "sam@…", "slack": "@sam"}), and a short
        `note` (what they own or decide, in a line). Only for clients that share their people
        list (the brief's `people`). When you meet someone who isn't on it (a PR reviewer, a tracker
        commenter), ASK the user first ("Is sam-k on GitHub the platform owner, Sam?"), then
        suggest it, and once they say yes, confirm_person. Never guess a role or a name."""
        return run(
            ctx,
            lambda db: {
                "suggested": service.propose_person(
                    db, client, role, name, handles or {}, source="mcp", note=note
                ),
                "next": "confirm_person once the user says yes, or keep=false if not",
            },
        )

    @server.tool(annotations=WRITE, structured_output=False)
    def confirm_person(ctx: Context, client: str, id: int, keep: bool = True) -> str:
        """The user's answer to a suggestion for the people list (`id` from propose_person or the
        brief's `people`): keep=true only when the user said yes in this conversation; false to
        drop it. The board's Needs you has the same choice."""
        return run(
            ctx,
            lambda db: {"done": service.confirm_person(db, client, id, keep, source="mcp")},
        )

    @server.tool(annotations=WRITE, structured_output=False)
    def record_handoff(
        ctx: Context,
        project: str,
        tracker_id: str,
        state: str,
        next_step: str = "",
        at: str = "",
        title: str = "",
        update: str = "",
        done: str = "",
        remaining: str = "",
        parent: str = "",
        session: str = "",
        waiting_on: str = "",
        since: str = "",
        unblocks_when: str = "",
        meanwhile: str = "",
        ask: str = "",
    ) -> str:
        """Where a ticket stands: `tracker_id` (ABC-123), `state` (todo, started, in progress,
        blocked, in review, needs re-approval, waiting on PR, approved, merged into parent,
        done), `update` and `next_step`.

        `in review`: waiting on a first review. `needs re-approval`: it was approved, changed
        since, and needs approving again. `waiting on PR`: it goes up as soon as another PR
        merges (say which in `update`).

        `blocked`: `update` says what's blocked and why, in a sentence or two. Add `waiting_on`
        (a role, never a name: "the platform lead") and `since` (ISO time it started waiting;
        default, when first recorded blocked). If this instance allows "blockers", also
        `unblocks_when` (exactly what unblocks it), `meanwhile` (what's happening meanwhile) and
        `ask` (what to ask for at standup, if anything). They stay with the ticket while it's
        blocked; standups show them in full.

        `approved`: its PR is approved and checks pass, ready to merge (Today suggests merging;
        merge only with the user's OK). `merged into parent` with `parent` (the ticket id): its PR
        was merged into another ticket's branch, not the default branch; it's done when the parent
        is recorded done.

        `update`: one plain sentence saying what changed, as you'd say it at standup, e.g. "CI
        now installs the release packages on the test account; waiting on the platform team's
        review". What happened and why it matters, not the ticket's title or its state. Never
        names, code, hostnames or credentials. The standup is written from these.
        `next_step`: this ticket's own next step, in plain words (at most 140 characters).
        `at` (YYYY-MM-DD or an ISO time) only to backfill earlier work: when that change really
        happened. `title`: the ticket's short title from the tracker, the first time you record
        a ticket. `session`: your own session id (in Claude Code, $CLAUDE_CODE_SESSION_ID), so
        your end-of-session update has it. `done` and `remaining` are refused unless this
        instance allows handoff notes."""

        def fn(db):
            h = work.record(
                db,
                project,
                tracker_id=tracker_id,
                state=state,
                next_step=next_step,
                at=at,
                title=title,
                update=update,
                parent=parent,
                source=SOURCE,
                done=done,
                remaining=remaining,
                session_id=session,
                waiting_on=waiting_on,
                since=since or None,
                unblocks_when=unblocks_when,
                meanwhile=meanwhile,
                ask=ask,
            )
            db.flush()
            out = {"recorded": True, "project": h.project.name, "tracker_id": h.tracker_id}
            if not work.titles(db, [h.project_id]).get((h.project_id, h.tracker_id)):
                out["title_missing"] = (
                    f"Ledger has no title for {h.tracker_id}. Record it again with title= "
                    f"(its short title from the tracker, at most {settings().title_max} "
                    "characters)."
                )
            late = sessions.reminder(db, h.project, h.session_id)
            if late:
                out["session_update"] = late
            return out

        return run(ctx, fn)

    @server.tool(annotations=WRITE, structured_output=False)
    def set_next_step(ctx: Context, project: str, next_step: str) -> str:
        """Set the project's next step (short)."""

        def fn(db):
            p = service.update_project(db, project, source=SOURCE, next_step=next_step.strip())
            return {"project": p.name, "next_step": p.next_step}

        return run(ctx, fn)

    @server.tool(annotations=WRITE, structured_output=False)
    def standup(ctx: Context, client: str, today: str = "") -> str:
        """The facts for a client's standup: the last working day before `today` (YYYY-MM-DD,
        default today), the tickets that moved, what's in progress and blocked, open questions,
        decisions not yet posted, the previous notes, and `todays_notes`: Ledger's own draft for
        today, or the notes already saved. On a standup day at or after the cutoff, the first
        call saves the draft as that day's notes; save_standup with approval still replaces
        them."""
        day = _date.fromisoformat(today) if today else None

        def fn(db):
            facts = work.standup(db, client, day)
            if day is None:
                t = work.todays_notes(db, client)
                n = t.get("notes")
                keys = ("wins", "yesterday", "today", "blockers", "details")
                facts["todays_notes"] = {
                    "state": t["state"],
                    **({k: getattr(n, k) for k in keys} if n else {k: t["draft"][k] for k in keys}),
                }
            # The user's optional people list for this client: roles stay roles in what's
            # stored; shown with names where the user turned that on.
            people = service.people_shown(db, service.client_name(db, client))
            listed = service.people_for_sessions(db, service.client_name(db, client))
            if listed is not None:
                facts["people"] = listed
            if people:
                notes = facts.get("todays_notes") or {}
                for k in ("wins", "yesterday", "today", "blockers", "details"):
                    if notes.get(k):
                        notes[k] = with_names(notes[k], people)
            return facts

        return run(ctx, fn)

    @server.tool(annotations=WRITE, structured_output=False)
    def save_standup(
        ctx: Context,
        client: str,
        date: str,
        yesterday: str,
        today: str,
        blockers: str = "",
        wins: str = "",
        details: str = "",
    ) -> str:
        """Save standup notes for a day (YYYY-MM-DD), only after the user approves them.
        `yesterday`: what the day was about overall (2-3 sentences, built from where the time
        went, not ticket by ticket); `today`: the main thing next; `blockers`: what waits on
        someone. `details`: notes for questions, not spoken: a line per ticket (where it stands,
        what's left, what it waits on, the likely question answered), the time split, open
        questions. `wins`: optional; usually part of `yesterday`.
        Saving again that day replaces them. Nothing that looks like a key, token, account
        number or ARN."""

        def fn(db):
            n = work.save_standup(
                db,
                client,
                date,
                yesterday=yesterday,
                today=today,
                blockers=blockers,
                wins=wins,
                details=details,
                source=SOURCE,
            )
            db.flush()
            return {"saved": True, "client": n.client, "date": n.day.isoformat()}

        return run(ctx, fn)

    @server.tool(annotations=WRITE, structured_output=False)
    def record_decision(
        ctx: Context, project: str, tracker_id: str, text: str, session: str = ""
    ) -> str:
        """The user decided something that has to go on the tracker: record it in the same turn,
        before drafting the post. Short, no people's names. It appears in every brief and
        standup until you call mark_posted with the id this returns. `session`: your own session
        id."""

        def fn(db):
            d = work.record_decision(
                db, project, tracker_id=tracker_id, text=text, source=SOURCE, session_id=session
            )
            db.flush()
            return {"recorded": True, "id": d.id, "tracker_id": d.tracker_id}

        return run(ctx, fn)

    @server.tool(annotations=WRITE, structured_output=False)
    def mark_posted(ctx: Context, id: int) -> str:
        """The decision with this id is now on the tracker: it leaves briefs and standups."""

        def fn(db):
            d = work.mark_posted(db, id, source=SOURCE)
            return {"posted": True, "id": d.id, "tracker_id": d.tracker_id}

        return run(ctx, fn)

    @server.tool(annotations=WRITE, structured_output=False)
    def drop_decision(ctx: Context, id: int, reason: str) -> str:
        """Remove a decision recorded by mistake (a duplicate, or one reversed), with the reason.
        Never mark such a decision posted: that would claim a post that didn't happen."""

        def fn(db):
            work.drop_decision(db, id, reason=reason, source=SOURCE)
            return {"dropped": True, "id": id}

        return run(ctx, fn)

    @server.tool(annotations=WRITE, structured_output=False)
    def record_question(
        ctx: Context,
        project: str,
        question: str,
        tracker_id: str = "",
        ask: str = "",
        session: str = "",
    ) -> str:
        """A question the user should take into their conversations: written to stand on its
        own, with the ticket if there is one and who to ask as a role, not a name. It stays in
        briefs, standups and the today view until it's ticked off. `session`: your own session
        id."""

        def fn(db):
            q = work.record_question(
                db,
                project,
                text=question,
                tracker_id=tracker_id,
                ask=ask,
                source=SOURCE,
                session_id=session,
            )
            db.flush()
            return {"recorded": True, "id": q.id}

        return run(ctx, fn)

    @server.tool(annotations=WRITE, structured_output=False)
    def answer_question(ctx: Context, id: int, answer: str = "") -> str:
        """Tick off a question the user says is answered, with the answer in a line if given."""

        def fn(db):
            q = work.answer_question(db, id, answer=answer, source=SOURCE)
            return {"answered": True, "id": q.id}

        return run(ctx, fn)

    @server.tool(annotations=WRITE, structured_output=False)
    def record_change(
        ctx: Context,
        project: str,
        kind: str,
        what: str,
        tracker_id: str = "",
        affects: str = "",
        waits_on: str = "",
        session: str = "",
    ) -> str:
        """Record a change as it happens, so the end-of-session update and the standup don't
        depend on memory. `kind`: "production" (you changed something there) or "ready"
        (prepared, waiting for a go-ahead). `what`: one plain sentence. `affects`: whether it
        affects anyone's work, and how ("nobody", "deploys pause for ten minutes"). `waits_on`,
        with "ready": whose go-ahead, as a role. `session`: your own session id. No names of
        people, hostnames, account numbers or credentials. Recording isn't permission: only
        change production when the user told you to."""

        def fn(db):
            c = sessions.record_change(
                db,
                project,
                kind=kind,
                text=what,
                tracker_id=tracker_id,
                affects=affects,
                waits_on=waits_on,
                session_id=session,
                source=SOURCE,
            )
            db.flush()
            return {"recorded": True, "id": c.id, "kind": c.kind}

        return run(ctx, fn)

    @server.tool(annotations=WRITE, structured_output=False)
    def settle_change(ctx: Context, id: int, applied: bool, affects: str = "") -> str:
        """A "ready" change (`ready_not_applied` in the brief) was applied: from now on it's a
        production change, with whom it `affects`. applied=false: it won't be, and is removed."""
        return run(
            ctx,
            lambda db: {
                "id": id,
                "done": sessions.settle_change(db, id, applied, affects=affects, source=SOURCE),
            },
        )

    @server.tool(annotations=READ, structured_output=False)
    def session_update(ctx: Context, session: str = "", client: str = "") -> str:
        """For the update the user pastes into a chat when a session wraps up: what this one
        session did and where things stand, not a day's or a client's roll-up. Returns what
        Ledger recorded under your `session` id since its last update from an earlier day, and
        the shape to write it in. You know what you actually did: write it from both, never
        adding what neither shows. `client`: only that client's part."""
        return run(ctx, lambda db: sessions.facts(db, session, client))

    @server.tool(annotations=WRITE, structured_output=False)
    def save_session_update(
        ctx: Context,
        client: str,
        title: str,
        done: str = "",
        production: str = "",
        ready: str = "",
        waiting: str = "",
        session: str = "",
        date: str = "",
    ) -> str:
        """Save this session's update for a client, only after the user approves it. `title`: one
        line. Each part is plain text, one sentence per line, empty when there is nothing:
        `done`, `production` (changed there), `ready` (not applied yet), `waiting`. Saving again
        the same day replaces it. Returns `paste`: the text to give the user."""

        def fn(db):
            u = sessions.save(
                db,
                session,
                client,
                title=title,
                done=done,
                production=production,
                ready=ready,
                waiting=waiting,
                day=date,
                source=SOURCE,
            )
            db.flush()
            return {
                "saved": True,
                "client": u.client,
                "date": u.day.isoformat(),
                "paste": sessions.for_people(db, u),
            }

        return run(ctx, fn)

    @server.tool(annotations=READ, structured_output=False)
    def time_day(ctx: Context, client: str, date: str = "") -> str:
        """A client's time for a day (YYYY-MM-DD, default today; client "all" for every client
        together, read only), ready to enter into the client's time tracker (`tracker`: its
        name, and where the time goes there): per row, start and end (24-hour, the instance's
        timezone), minutes, the tracker's project and the description to enter; and whether the
        day was already entered. Before entering it, settle `to_settle` with the user:
        `possible` time (keep or drop: settle_possible), `without_ticket` rows (give them a
        ticket: correct_time) and proposals (kept or dropped on the Time page). Ask about `gaps`
        (meetings or work outside a session?) and `unassigned_folders` too; they don't block.

        A `possible` block with `unattended` true is replies that kept finishing long after
        the last prompt (`last_activity_before`), with nobody asking anything: not counted
        until kept (keep it if the user was there, or the work was theirs to bill).

        The daily check, in one pass: for each `possible` block, look at what was asked around
        `last_activity_before` and `first_activity_after` in the session's own log, and for each
        row with `ticket_from` "branch" (or "prompt": the ticket the session's prompts named),
        whether that work was really that ticket; `prompts_named` lists other tickets the
        prompts named while it was worked, the likeliest candidates. Show the user
        ONE list with a suggestion per item (keep, drop, or move to another ticket), then apply
        every answer at once with settle_day. A row's `worked` is when its minutes fell: a row
        billed 16:45-17:00 that worked 16:50-17:05 already covers work at 17:02, so never add
        time for it again."""

        def fn(db):
            d = _date.fromisoformat(date) if date else _today()
            name = _client_or_all(db, client)
            view = timetrack.day(db, name, d)
            ids = [p.id for p in view["projects"]]
            return timetrack.for_session(view, work.titles(db, ids))

        return run(ctx, fn)

    @server.tool(annotations=WRITE, structured_output=False)
    def settle_day(ctx: Context, client: str, date: str, decisions: list[dict]) -> str:
        """Apply the day's check in one go, once the user has said yes to the list. Each
        decision is one of:
          {"possible": "<id from time_day>", "keep": true|false, "ticket": "ABC-1" (optional)}
          {"project": "...", "start": ISO, "end": ISO, "ticket": "...", "note": "..."}  (a
            correction: replaces what was computed there, e.g. moving a stretch to its ticket)
          {"start": ISO, "end": ISO, "not_billable": "why"}
        ISO times with the timezone. All or nothing: if one is refused, none is applied."""

        def fn(db):
            return timetrack.settle_day(
                db,
                service.time_client(db, client),
                _date.fromisoformat(date),
                decisions,
                source="mcp",
            )

        return run(ctx, fn)

    @server.tool(annotations=READ, structured_output=False)
    def time_week(ctx: Context, client: str, date: str = "") -> str:
        """The week (Monday to Sunday) containing `date`, for a client or every client together
        (client "all": with each client's total): each day's total, whether it was entered
        yet or changed since, and proposals waiting. `not_entered`, if this instance looks back
        (`unentered_days`): every day before today with time not in the client's tracker yet,
        this week's and earlier ones', and every entered day whose work changed since
        (`changed_since_entered`); check and enter those too."""

        def fn(db):
            d = _date.fromisoformat(date) if date else _today()
            w = timetrack.week(db, _client_or_all(db, client), d)
            return {
                "week_of": w["monday"].isoformat(),
                "days": [
                    {
                        "date": x["day"].isoformat(),
                        "minutes": round(x["minutes"]),
                        "entered": bool(x["entered"]) and not x["entered"]["changed"],
                        "changed_since_entered": bool(x["entered"] and x["entered"]["changed"]),
                        "proposals_waiting": x["proposals"],
                    }
                    for x in w["days"]
                ],
                "minutes": round(w["minutes"]),
                "by_client": [{"client": c, "minutes": round(m)} for c, m in w["by_client"]],
                "not_entered": [
                    {
                        "client": u["client"],
                        "date": u["day"].isoformat(),
                        "minutes": round(u["minutes"]),
                        "changed_since_entered": u["changed"],
                    }
                    for u in timetrack.unentered(db, _client_or_all(db, client))
                ],
            }

        return run(ctx, fn)

    @server.tool(annotations=READ, structured_output=False)
    def token_use(ctx: Context, client: str, start: str = "", end: str = "") -> str:
        """Tokens a client's sessions used from `start` to `end` (YYYY-MM-DD, inclusive; this
        month so far by default), for a client or every client together ("all"): per project
        and per model, the cost at API prices, and each one's share of the user's subscription
        when they've said what they pay (null otherwise). Counts only, never anything said."""
        from . import tokenuse

        def fn(db):
            today = _today()
            a = _date.fromisoformat(start) if start else today.replace(day=1)
            b = _date.fromisoformat(end) if end else today
            t = tokenuse.summary(db, _client_or_all(db, client), a, b)

            def row(x, name):
                return {
                    name: x.get(name),
                    "replies": x["replies"],
                    **{k: x[k] for k in tokenuse.COUNTS},
                    "api_usd": round(x["api_usd"], 2),
                    "subscription_share_usd": round(x["share_usd"], 2)
                    if t["subscription"]
                    else None,
                }

            return {
                "start": a.isoformat(),
                "end": b.isoformat(),
                "total": {k: v for k, v in row(t["total"], "x").items() if k != "x"},
                "projects": [row(x, "project") for x in t["projects"]],
                "models": [row(x, "model") for x in t["models"]],
                "models_without_a_price": t["unpriced"],
            }

        return run(ctx, fn)

    @server.tool(annotations=WRITE, structured_output=False)
    def mark_entered(
        ctx: Context,
        client: str,
        date: str,
        settled: bool = False,
        entries: list[dict] | None = None,
        keep_as_entered: bool = False,
    ) -> str:
        """After entering a day's rows into the client's time tracker (and checking them there):
        remember it, with a copy of what went in, so the day isn't entered twice. A later change
        to that day shows as changed since entered. Refused while the day has anything in
        `to_settle` (see time_day), unless the user said to enter the day as it is: then pass
        settled=true.

        `entries`: what the tracker has for the day when it differs from Ledger's rows (a day
        entered before Ledger knew about it, or changed in the tracker): a list of {start, end
        (ISO times with a timezone), project, description} read from the tracker. Ledger keeps
        that copy as what was billed, and its own record as evidence; nothing else changes.

        `keep_as_entered`: for a day already entered that shows as changed since, when the user
        says what's in the tracker is right: it stays as entered, and stops showing as changed
        until its work changes again. Nothing is entered or copied."""

        def fn(db):
            if keep_as_entered:
                t = timetrack.keep_entered(
                    db, service.time_client(db, client), _date.fromisoformat(date), source=SOURCE
                )
                return {"kept_as_entered": True, "date": t.day.isoformat()}
            t = timetrack.mark_entered(
                db,
                service.time_client(db, client),
                _date.fromisoformat(date),
                source=SOURCE,
                settled=settled,
                entries=entries,
            )
            return {
                "entered": True,
                "date": t.day.isoformat(),
                "minutes": round(t.minutes),
                "copied_from_tracker": bool(t.from_tracker),
            }

        return run(ctx, fn)

    @server.tool(annotations=WRITE, structured_output=False)
    def settle_possible(
        ctx: Context, client: str, date: str, id: str, keep: bool, tracker_id: str = ""
    ) -> str:
        """Possible time from time_day (quick prompts with long gaps, not counted): keep it (as
        time entered by hand, with its ticket or `tracker_id`) or drop it (not suggested again).
        Only as the user says, never on your own judgement."""

        def fn(db):
            done = timetrack.settle_possible(
                db,
                service.time_client(db, client),
                _date.fromisoformat(date),
                id,
                keep,
                tracker_id or None,
            )
            return {"done": done}

        return run(ctx, fn)

    @server.tool(annotations=WRITE, structured_output=False)
    def record_time(
        ctx: Context, project: str, start: str, end: str, tracker_id: str = "", note: str = ""
    ) -> str:
        """Time the user spent that no session activity recorded (a call, a meeting, work away
        from the coding assistant), as ISO times with a timezone. A proposal: the user keeps or
        drops it on the Time page; it counts only once kept. Session work is recorded
        automatically: don't log that here."""

        def fn(db):
            try:
                s, e = datetime.fromisoformat(start), datetime.fromisoformat(end)
            except ValueError:
                return {"error": "start and end must be ISO times, e.g. 2026-01-15T09:30:00+00:00"}
            t = timetrack.propose(db, project, s, e, tracker_id or None, note or None)
            db.flush()
            return {"proposed": True, "id": t.id, "note": "Waiting for the user to keep it."}

        return run(ctx, fn)

    @server.tool(annotations=WRITE, structured_output=False)
    def correct_time(
        ctx: Context,
        project: str,
        start: str,
        end: str,
        tracker_id: str = "",
        note: str = "",
        exact: bool = False,
    ) -> str:
        """The user's correction of computed time (ISO times with a timezone): replaces whatever
        was computed in that stretch, like the Correct button. Only when they ask for it. A
        not-billable stretch inside it stays not billable; pass on the answer's `note`, if any.
        To move a row of time_day to another ticket, correct its `worked` times, not its billed
        start and end: those sit on whole steps, so the minutes between would be left behind.
        `exact`: copied from the time tracker as it is there (a day entered before Ledger knew
        about it): its minutes are kept, not rounded, so Ledger matches the tracker."""

        def fn(db):
            t = timetrack.add_entry(
                db,
                project,
                datetime.fromisoformat(start),
                datetime.fromisoformat(end),
                tracker_id or None,
                note or None,
                exact=exact,
            )
            c = timetrack.correction_check(db, t)
            tz = ZoneInfo(settings().timezone)
            return {
                "corrected": True,
                "id": t.id,
                "exact": exact,
                # Minutes worked inside it, when it bills a step or more over them; and the
                # not-billable stretches it leaves out (they always win). Tell the user (#75).
                "worked_inside_minutes": round(c["worked_inside"])
                if c["worked_inside"] is not None
                else None,
                "skips_not_billable": [
                    f"{a.astimezone(tz):%H:%M}-{b.astimezone(tz):%H:%M}" for a, b in c["skips"]
                ],
                "note": timetrack.correction_note(c),
            }

        return run(ctx, fn)

    @server.tool(annotations=WRITE, structured_output=False)
    def exclude_time(ctx: Context, client: str, start: str, end: str, reason: str) -> str:
        """Mark a stretch (ISO times with a timezone) as not billable, with the reason: it counts
        as nothing and is never entered into the time tracker. Only when the user asks for it.
        For a client with clients inside it, the stretch isn't billable for any of them: `ids`
        has one row per client."""

        def fn(db):
            made = timetrack.exclude(
                db,
                service.time_client(db, client),
                datetime.fromisoformat(start),
                datetime.fromisoformat(end),
                reason,
            )
            db.flush()
            # One row per client for a client with clients inside it; remove_time takes each.
            return {"excluded": True, "id": made[0].id, "ids": [t.id for t in made]}

        return run(ctx, fn)

    @server.tool(annotations=WRITE, structured_output=False)
    def remove_time(ctx: Context, id: int) -> str:
        """Remove a hand-entered time row by its id from time_day: a correction, a not-billable
        stretch, or a proposal to drop. Only when the user asks. Computed time can't be removed:
        correct it or exclude it instead."""

        def fn(db):
            timetrack.remove(db, id, source=SOURCE)
            return {"removed": True, "id": id}

        return run(ctx, fn)

    return server


# ---- HTTP -------------------------------------------------------------------------------------


class BearerGate:
    """Refuse any HTTP request without a valid token before MCP sees it."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        if scope.get("path") == "/healthz":
            return await respond(send, 200, b"ok", b"text/plain")
        header = dict(scope.get("headers") or []).get(b"authorization", b"").decode()
        if not tokens.valid(tokens.bearer(header)):
            return await respond(
                send,
                401,
                b'{"error":"bearer token required"}',
                b"application/json",
                [(b"www-authenticate", b'Bearer realm="ledger"')],
            )
        return await self.app(scope, receive, send)


async def respond(send, status: int, body: bytes, content_type: bytes, extra=()):
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", content_type),
                (b"content-length", str(len(body)).encode()),
                *extra,
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


def starlette_app(server: MCPServer):
    """The MCP app, serving at /mcp, without the token gate."""
    from mcp.server.transport_security import TransportSecuritySettings

    return server.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )


def http_app(server: MCPServer | None = None):
    """MCP alone: everything behind the bearer token."""
    return BearerGate(starlette_app(server or build()))
