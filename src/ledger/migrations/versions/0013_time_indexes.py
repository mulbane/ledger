"""indexes for reading a day's time: events by time, entries and handoffs by project and time

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-26
"""

from __future__ import annotations

from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_activity_events_at", "activity_events", ["at"])
    op.create_index("ix_time_entries_project_start", "time_entries", ["project_id", "start"])
    op.create_index("ix_handoffs_project_created", "handoffs", ["project_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_handoffs_project_created", table_name="handoffs")
    op.drop_index("ix_time_entries_project_start", table_name="time_entries")
    op.drop_index("ix_activity_events_at", table_name="activity_events")
