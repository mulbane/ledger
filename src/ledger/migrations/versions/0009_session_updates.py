"""what one session did: its id on what it records, changes, and end-of-session updates

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-20
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

DT = sa.DateTime(timezone=True).with_variant(mysql.DATETIME(fsp=6), "mysql", "mariadb")
TABLE = {"mysql_charset": "utf8mb4", "mysql_collate": "utf8mb4_bin"}

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ("handoffs", "decisions", "questions"):
        with op.batch_alter_table(table) as b:
            b.add_column(sa.Column("session_id", sa.String(length=100), nullable=True))
    op.create_table(
        "changes",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("tracker_id", sa.String(length=20), nullable=True),
        sa.Column("kind", sa.String(length=10), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("affects", sa.Text(), nullable=True),
        sa.Column("waits_on", sa.String(length=80), nullable=True),
        sa.Column("session_id", sa.String(length=100), nullable=True),
        sa.Column("source", sa.String(length=50), nullable=False),
        sa.Column("created_at", DT, nullable=False),
        sa.Column("applied_at", DT, nullable=True),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("fk_changes_project_id_projects"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_changes")),
        **TABLE,
    )
    op.create_index(op.f("ix_changes_project_id"), "changes", ["project_id"])
    op.create_table(
        "session_updates",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("session_id", sa.String(length=100), nullable=False),
        sa.Column("client", sa.String(length=100), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("done", sa.Text(), nullable=False),
        sa.Column("production", sa.Text(), nullable=False),
        sa.Column("ready", sa.Text(), nullable=False),
        sa.Column("waiting", sa.Text(), nullable=False),
        sa.Column("saved_by", sa.String(length=50), nullable=False),
        sa.Column("saved_at", DT, nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_session_updates")),
        sa.UniqueConstraint(
            "session_id", "client", "day", name=op.f("uq_session_updates_session_id_client_day")
        ),
        **TABLE,
    )
    op.create_index(op.f("ix_session_updates_day"), "session_updates", ["day"])


def downgrade() -> None:
    op.drop_index(op.f("ix_session_updates_day"), table_name="session_updates")
    op.drop_table("session_updates")
    op.drop_index(op.f("ix_changes_project_id"), table_name="changes")
    op.drop_table("changes")
    for table in ("questions", "decisions", "handoffs"):
        with op.batch_alter_table(table) as b:
            b.drop_column("session_id")
