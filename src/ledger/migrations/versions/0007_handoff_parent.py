"""a ticket merged into another ticket's branch remembers which

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-14
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("handoffs") as b:
        b.add_column(sa.Column("parent", sa.String(length=20), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("handoffs") as b:
        b.drop_column("parent")
