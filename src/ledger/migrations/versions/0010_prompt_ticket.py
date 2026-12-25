"""the ticket a session's prompts named (never the prompt's text)

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-25
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("activity_events") as b:
        b.add_column(sa.Column("prompt_ticket", sa.String(length=20), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("activity_events") as b:
        b.drop_column("prompt_ticket")
