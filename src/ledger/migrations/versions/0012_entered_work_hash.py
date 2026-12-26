"""an entered day remembers the work as it was, so a change of rounding isn't a change of work

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("entered_days") as b:
        b.add_column(sa.Column("work_hash", sa.String(64), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("entered_days") as b:
        b.drop_column("work_hash")
