"""workspace short id

Workspace URLs become `/workspaces/<name>-<short_id>` instead of the UUID. Existing
workspaces get a random 8-character id (lowercase letters and digits, like
`app.models.workspace.new_short_id`); new ones get theirs from the model.

Revision ID: a7c2e4f19b30
Revises: 3b9e5c71a2d4
Create Date: 2026-11-29 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a7c2e4f19b30"
down_revision: str | None = "3b9e5c71a2d4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# 8 characters drawn from a-z0-9. The `0 * length(id)` term ties the subquery to its row,
# so Postgres draws new characters for each workspace instead of reusing one result.
BACKFILL = """
UPDATE workspaces SET short_id = (
    SELECT string_agg(
        substr('abcdefghijklmnopqrstuvwxyz0123456789', 1 + floor(random() * 36)::int, 1), ''
    )
    FROM generate_series(1, 8 + 0 * length(workspaces.id::text))
)
"""


def upgrade() -> None:
    op.add_column("workspaces", sa.Column("short_id", sa.Text(), nullable=True))
    op.execute(BACKFILL)
    op.alter_column("workspaces", "short_id", nullable=False)
    op.create_unique_constraint("uq_workspaces_short_id", "workspaces", ["short_id"])


def downgrade() -> None:
    op.drop_constraint("uq_workspaces_short_id", "workspaces", type_="unique")
    op.drop_column("workspaces", "short_id")
