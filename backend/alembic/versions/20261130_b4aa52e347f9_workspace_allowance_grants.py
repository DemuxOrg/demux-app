"""workspace allowance grants (extra new workspaces from support)

When a user has created their 5 new workspaces for the month and emails support, an
admin can give extra for the current month from /admin/users/[id]. One row per grant
(who gave how many, for which month), so the history stays; a month's extras add up.

Revision ID: b4aa52e347f9
Revises: d0c19de3d5d9
Create Date: 2026-11-30 13:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b4aa52e347f9"
down_revision: str | None = "d0c19de3d5d9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "workspace_allowance_grants",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("month", sa.Date(), nullable=False),
        sa.Column("extra", sa.Integer(), nullable=False),
        sa.Column("granted_by", sa.UUID(), nullable=True),
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["granted_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_workspace_allowance_grants_user_month",
        "workspace_allowance_grants",
        ["user_id", "month"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_workspace_allowance_grants_user_month", table_name="workspace_allowance_grants"
    )
    op.drop_table("workspace_allowance_grants")
