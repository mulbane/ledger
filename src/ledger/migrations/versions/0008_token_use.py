"""the tokens each reply used, per project and ticket

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-17
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

DT = sa.DateTime(timezone=True).with_variant(mysql.DATETIME(fsp=6), "mysql", "mariadb")
TABLE = {"mysql_charset": "utf8mb4", "mysql_collate": "utf8mb4_bin"}

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "token_use",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("key", sa.String(length=200), nullable=False),
        sa.Column("at", DT, nullable=False),
        sa.Column("tool", sa.String(length=10), nullable=False),
        sa.Column("session_id", sa.String(length=100), nullable=False),
        sa.Column("model", sa.String(length=80), nullable=False),
        sa.Column("fast", sa.Boolean(), nullable=False),
        sa.Column("dir", sa.String(length=200), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=True),
        sa.Column("tracker_id", sa.String(length=20), nullable=True),
        sa.Column("input", sa.BigInteger(), nullable=False),
        sa.Column("cache_write_5m", sa.BigInteger(), nullable=False),
        sa.Column("cache_write_1h", sa.BigInteger(), nullable=False),
        sa.Column("cache_read", sa.BigInteger(), nullable=False),
        sa.Column("output", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("fk_token_use_project_id_projects"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_token_use")),
        sa.UniqueConstraint("key", name=op.f("uq_token_use_key")),
        **TABLE,
    )
    op.create_index(op.f("ix_token_use_at"), "token_use", ["at"])
    op.create_index(op.f("ix_token_use_project_id"), "token_use", ["project_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_token_use_project_id"), table_name="token_use")
    op.drop_index(op.f("ix_token_use_at"), table_name="token_use")
    op.drop_table("token_use")
