"""estimates: time before tracking began, estimated from commit history

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-13
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

# As in 0001: microseconds on MariaDB/MySQL, time zones elsewhere.
DT = sa.DateTime(timezone=True).with_variant(mysql.DATETIME(fsp=6), "mysql", "mariadb")


def upgrade() -> None:
    op.create_table(
        "estimates",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "project_id",
            sa.Integer(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("source", sa.String(length=10), nullable=False),
        sa.Column("start", DT, nullable=False),
        sa.Column("end", DT, nullable=False),
        sa.Column("commits", sa.Integer(), nullable=False),
        sa.Column("created_at", DT, nullable=False),
    )
    op.create_index("ix_estimates_project_id", "estimates", ["project_id"])


def downgrade() -> None:
    op.drop_index("ix_estimates_project_id", table_name="estimates")
    op.drop_table("estimates")
