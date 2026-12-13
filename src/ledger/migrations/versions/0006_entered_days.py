"""the table of days entered into a time tracker gets a name that isn't one tracker's

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-14
"""

from __future__ import annotations

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.rename_table("toggl_days", "entered_days")
    # The one-day-per-client rule follows the table's new name.
    with op.batch_alter_table("entered_days") as b:
        b.drop_constraint("uq_toggl_days_client_day", type_="unique")
        b.create_unique_constraint("uq_entered_days_client_day", ["client", "day"])


def downgrade() -> None:
    with op.batch_alter_table("entered_days") as b:
        b.drop_constraint("uq_entered_days_client_day", type_="unique")
        b.create_unique_constraint("uq_toggl_days_client_day", ["client", "day"])
    op.rename_table("entered_days", "toggl_days")
