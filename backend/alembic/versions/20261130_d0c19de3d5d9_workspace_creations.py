"""workspace creations (monthly allowance of new workspaces)

One row per workspace a user creates, kept when the workspace is deleted, so the
allowance (5 new workspaces per calendar month, app/services/workspaces.py) can't be
reset by deleting and creating again. Existing workspaces are backfilled with their
own creation date; workspaces deleted before this migration are not known.

Revision ID: d0c19de3d5d9
Revises: 035dabf7836e
Create Date: 2026-11-30 12:05:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d0c19de3d5d9"
down_revision: str | None = "035dabf7836e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "workspace_creations",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("workspace_id", sa.UUID(), nullable=True),
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_workspace_creations_user_created",
        "workspace_creations",
        ["user_id", "created_at"],
    )
    op.execute(
        """
        INSERT INTO workspace_creations (user_id, workspace_id, created_at, updated_at)
        SELECT user_id, id, created_at, created_at FROM workspaces
        """
    )


def downgrade() -> None:
    op.drop_index("ix_workspace_creations_user_created", table_name="workspace_creations")
    op.drop_table("workspace_creations")
