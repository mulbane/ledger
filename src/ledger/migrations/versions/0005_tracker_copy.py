"""an entered day keeps a copy of what's in the tracker

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-13
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("toggl_days") as b:
        b.add_column(sa.Column("entries", sa.Text(), nullable=True))
        b.add_column(
            sa.Column("from_tracker", sa.Boolean(), nullable=False, server_default=sa.false())
        )


def downgrade() -> None:
    with op.batch_alter_table("toggl_days") as b:
        b.drop_column("from_tracker")
        b.drop_column("entries")
