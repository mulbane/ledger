"""a handoff's one-sentence update and the ticket's own next step

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-11
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("handoffs") as b:
        b.add_column(sa.Column("update_line", sa.Text(), nullable=True))
        b.add_column(sa.Column("next_line", sa.String(length=200), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("handoffs") as b:
        b.drop_column("next_line")
        b.drop_column("update_line")
