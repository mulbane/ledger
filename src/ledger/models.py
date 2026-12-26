from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Date,
    Double,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from .db import UTCDateTime, utcnow


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "pk": "pk_%(table_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ix": "ix_%(column_0_label)s",
        }
    )


class Project(Base):
    """A piece of work the owner added. Nothing here reads a code host or a tracker."""

    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    # Who the work is for: time, standups and the board are grouped by client.
    client: Mapped[str | None] = mapped_column(String(100))
    # Repo folder names that belong to this project: activity is matched on the server.
    dirs: Mapped[list | None] = mapped_column(JSON)
    # active | parked
    status: Mapped[str] = mapped_column(String(20), default="active")
    priority: Mapped[int] = mapped_column(Integer, default=3)
    next_step: Mapped[str | None] = mapped_column(Text)
    next_step_set_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    # Standing rules shown to sessions in the brief. Owner only.
    rules: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    handoffs: Mapped[list[Handoff]] = relationship(
        back_populates="project", order_by="desc(Handoff.created_at)"
    )


class Handoff(Base):
    """Where a ticket stands: its id, its state, and when. Prose only if the instance allows it."""

    __tablename__ = "handoffs"
    __table_args__ = (Index("ix_handoffs_project_created", "project_id", "created_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    source: Mapped[str] = mapped_column(String(50))
    tracker_id: Mapped[str] = mapped_column(String(20))
    state: Mapped[str] = mapped_column(String(20))
    # Only when references_only is off (or "handoff_notes" is allowed).
    done: Mapped[str | None] = mapped_column(Text)
    remaining: Mapped[str | None] = mapped_column(Text)
    # One plain sentence: what changed (for standups), and the ticket's own next step.
    update_line: Mapped[str | None] = mapped_column(Text)
    # With "merged into parent": the ticket whose branch this one was merged into.
    parent: Mapped[str | None] = mapped_column(String(20))
    # While blocked: what it waits on, as JSON: {"waiting_on": a role, "since": ISO time, and,
    # if the instance allows "blockers", "unblocks_when", "meanwhile", "ask"}.
    blocker: Mapped[str | None] = mapped_column(Text)
    next_line: Mapped[str | None] = mapped_column(String(200))
    # The coding session that recorded it, when known (its tool's own id, as in activity).
    session_id: Mapped[str | None] = mapped_column(String(100))

    project: Mapped[Project] = relationship(back_populates="handoffs")


class Ticket(Base):
    """A ticket's short title, given by a session from the tracker. One per project and ticket."""

    __tablename__ = "tickets"
    __table_args__ = (UniqueConstraint("project_id", "tracker_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    tracker_id: Mapped[str] = mapped_column(String(20))
    title: Mapped[str] = mapped_column(String(200))


class Decision(Base):
    """A decision that has to reach the tracker: listed in briefs and standups until posted."""

    __tablename__ = "decisions"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    tracker_id: Mapped[str] = mapped_column(String(20))
    text: Mapped[str] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(50))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    posted_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    posted_by: Mapped[str | None] = mapped_column(String(50))
    # The coding session that recorded it, when known (its tool's own id, as in activity).
    session_id: Mapped[str | None] = mapped_column(String(100))

    project: Mapped[Project] = relationship()


class Question(Base):
    """A standing question to take into conversations, until it is ticked off."""

    __tablename__ = "questions"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    tracker_id: Mapped[str | None] = mapped_column(String(20))
    text: Mapped[str] = mapped_column(Text)
    ask: Mapped[str | None] = mapped_column(String(80))  # who to ask, as a role
    source: Mapped[str] = mapped_column(String(50))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    answered_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    answer: Mapped[str | None] = mapped_column(Text)
    answered_by: Mapped[str | None] = mapped_column(String(50))
    # The coding session that recorded it, when known (its tool's own id, as in activity).
    session_id: Mapped[str | None] = mapped_column(String(100))

    project: Mapped[Project] = relationship()


class StandupNote(Base):
    """Standup notes for one client and day. Saving again that day replaces them."""

    __tablename__ = "standup_notes"
    __table_args__ = (UniqueConstraint("client", "day"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    client: Mapped[str] = mapped_column(String(100))
    day: Mapped[date] = mapped_column(Date)
    yesterday: Mapped[str] = mapped_column(Text, default="")
    today: Mapped[str] = mapped_column(Text, default="")
    blockers: Mapped[str] = mapped_column(Text, default="")
    wins: Mapped[str] = mapped_column(Text, default="")
    details: Mapped[str] = mapped_column(Text, default="")
    saved_by: Mapped[str] = mapped_column(String(50))
    saved_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class Change(Base):
    """Something a session changed on production, or prepared and left waiting for a go-ahead."""

    __tablename__ = "changes"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    tracker_id: Mapped[str | None] = mapped_column(String(20))
    kind: Mapped[str] = mapped_column(String(10))  # production | ready
    text: Mapped[str] = mapped_column(Text)
    affects: Mapped[str | None] = mapped_column(Text)  # whether it affects anyone's work
    waits_on: Mapped[str | None] = mapped_column(String(80))  # ready: whose go-ahead, as a role
    session_id: Mapped[str | None] = mapped_column(String(100))
    source: Mapped[str] = mapped_column(String(50))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    # When a "ready" change was applied: from then on it's a production change.
    applied_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    project: Mapped[Project] = relationship()


class SessionUpdate(Base):
    """What one session did for one client, written by the session to paste into a chat. Saving
    again that day replaces it."""

    __tablename__ = "session_updates"
    __table_args__ = (UniqueConstraint("session_id", "client", "day"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[str] = mapped_column(String(100))
    client: Mapped[str] = mapped_column(String(100))
    day: Mapped[date] = mapped_column(Date, index=True)
    title: Mapped[str] = mapped_column(String(200))
    done: Mapped[str] = mapped_column(Text, default="")
    production: Mapped[str] = mapped_column(Text, default="")
    ready: Mapped[str] = mapped_column(Text, default="")
    waiting: Mapped[str] = mapped_column(Text, default="")
    saved_by: Mapped[str] = mapped_column(String(50))
    saved_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class ActivityEvent(Base):
    """A prompt or a finished reply in a coding session. The branch itself is never stored:
    only the ticket in it, or, without one, a safe label (main, dev… or "another branch")."""

    __tablename__ = "activity_events"
    # Every day of time reads its events by `at`.
    __table_args__ = (
        UniqueConstraint("session_id", "event", "at"),
        Index("ix_activity_events_at", "at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(UTCDateTime)
    event: Mapped[str] = mapped_column(String(10))  # prompt | stop
    session_id: Mapped[str] = mapped_column(String(100))
    dir: Mapped[str] = mapped_column(String(200))
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id", ondelete="SET NULL"))
    tracker_id: Mapped[str | None] = mapped_column(String(20))
    branch_label: Mapped[str | None] = mapped_column(String(20))  # only when there's no ticket
    # On a prompt: the ticket the session's prompts named (one of the client's known tickets),
    # held until another is named or the branch's ticket changes. Never the prompt's text.
    prompt_ticket: Mapped[str | None] = mapped_column(String(20))
    source: Mapped[str] = mapped_column(String(10), default="live")  # live | import


class TokenUse(Base):
    """The tokens one reply used, read from the session's own record by the importer: counts
    and the model only, never anything said. Matched to a project by folder and to a ticket by
    branch, as activity is, so tokens follow the same client, project and ticket as time."""

    __tablename__ = "token_use"

    id: Mapped[int] = mapped_column(primary_key=True)
    #: The reply's own id from its tool ("claude:msg_…", "codex:<session>:<time>"), so
    #: importing the same session again changes nothing.
    key: Mapped[str] = mapped_column(String(200), unique=True)
    at: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    tool: Mapped[str] = mapped_column(String(10))  # claude | codex
    session_id: Mapped[str] = mapped_column(String(100))
    model: Mapped[str] = mapped_column(String(80))
    fast: Mapped[bool] = mapped_column(Boolean, default=False)
    dir: Mapped[str] = mapped_column(String(200))
    project_id: Mapped[int | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), index=True
    )
    tracker_id: Mapped[str | None] = mapped_column(String(20))
    input: Mapped[int] = mapped_column(BigInteger, default=0)  # not cached
    cache_write_5m: Mapped[int] = mapped_column(BigInteger, default=0)
    cache_write_1h: Mapped[int] = mapped_column(BigInteger, default=0)
    cache_read: Mapped[int] = mapped_column(BigInteger, default=0)
    output: Mapped[int] = mapped_column(BigInteger, default=0)


class TimeEntry(Base):
    """Time entered or corrected by hand. Wherever one exists it wins over computed time."""

    __tablename__ = "time_entries"
    __table_args__ = (Index("ix_time_entries_project_start", "project_id", "start"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    tracker_id: Mapped[str | None] = mapped_column(String(20))
    note: Mapped[str | None] = mapped_column(String(140))
    # Not billable: wins over computed time like any entry, but counts as nothing.
    excluded: Mapped[bool] = mapped_column(Boolean, default=False)
    start: Mapped[datetime] = mapped_column(UTCDateTime)
    end: Mapped[datetime] = mapped_column(UTCDateTime)
    # From a session's record_time: waits to be kept or dropped; counts only once kept.
    proposed: Mapped[bool] = mapped_column(Boolean, default=False)
    # Copied from a time tracker as it is there: its minutes are kept, never rounded.
    exact: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    project: Mapped[Project] = relationship()


class Estimate(Base):
    """Time worked before tracking began, estimated from something else (commit times from git
    history). Never billed and never on the Time page: shown only in a project's time spent,
    always labelled as an estimate."""

    __tablename__ = "estimates"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    source: Mapped[str] = mapped_column(String(10), default="git")
    start: Mapped[datetime] = mapped_column(UTCDateTime)
    end: Mapped[datetime] = mapped_column(UTCDateTime)
    commits: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    project: Mapped[Project] = relationship()


class EnteredDay(Base):
    """A client's day entered into its time tracker. `rows_hash` is the day as it was entered
    and `work_hash` the work it was made from (the exact time, before rounding): the day shows
    as "changed since it was entered" only once both differ, so a change of rounding isn't a
    change of work."""

    __tablename__ = "entered_days"
    __table_args__ = (UniqueConstraint("client", "day"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    client: Mapped[str] = mapped_column(String(100))
    day: Mapped[date] = mapped_column(Date)
    minutes: Mapped[float] = mapped_column(Double)
    rows_hash: Mapped[str] = mapped_column(String(64))
    # Empty for a day entered before 0.4.12 (until it's kept as entered).
    work_hash: Mapped[str | None] = mapped_column(String(64))
    # What's in the tracker for the day, as JSON: [{start, end, minutes, project, description}].
    # Shown first for an entered day; Ledger's own record stays underneath as evidence.
    entries: Mapped[str | None] = mapped_column(Text)
    # Copied from the tracker (a day entered before Ledger knew about it): the tracker's word is
    # final, so Ledger's differing record never shows the day as changed.
    from_tracker: Mapped[bool] = mapped_column(Boolean, default=False)
    entered_by: Mapped[str] = mapped_column(String(50))
    entered_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class WriteLog(Base):
    """Every write, for the hourly cap and for audit."""

    __tablename__ = "write_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    source: Mapped[str] = mapped_column(String(50))
    action: Mapped[str] = mapped_column(String(50))
    project: Mapped[str | None] = mapped_column(String(100))
    detail: Mapped[str | None] = mapped_column(Text)


class ApiToken(Base):
    """An API token for MCP and the activity hook. Only its SHA-256 is stored."""

    __tablename__ = "api_tokens"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    prefix: Mapped[str] = mapped_column(String(16))  # shown in listings, never enough to use
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    last_used_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class User(Base):
    """A person who signs in to the board (auth_mode = "local"). Only an argon2 hash is stored."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(100), unique=True)
    password_hash: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class Meta(Base):
    """Instance values Ledger keeps for itself, such as the generated session secret."""

    __tablename__ = "meta"

    key: Mapped[str] = mapped_column(String(50), primary_key=True)
    value: Mapped[str] = mapped_column(Text)
