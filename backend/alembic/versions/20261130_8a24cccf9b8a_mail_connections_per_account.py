"""mail connections per account (Gmail and/or Outlook)

Connections move from the workspace to the Demux account: a user connects Gmail,
Outlook or both once, and each workspace says which one it reads
(`workspaces.mail_provider`). Deleting a workspace no longer deletes its connection.

Data is carried over:

- every workspace gets the provider of the connection it read;
- connections without tokens (disconnected by the user) are dropped: the workspaces
  that read them ask to connect that provider again;
- each user keeps one connection per provider: a readable one first, then one a
  workspace read, then the most recently updated. A user whose two workspaces read two
  different Gmail (or Outlook) accounts ends up with one: both workspaces read it.

The downgrade gives each workspace its own copy of the connection it reads, keeps one
waiting connection per user with a free slot, and drops `workspaces.mail_provider`.
Copies of an Outlook connection share a refresh token Microsoft rotates: after a
downgrade, all but one may need reconnecting.

Revision ID: 8a24cccf9b8a
Revises: a7c2e4f19b30
Create Date: 2026-11-30 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "8a24cccf9b8a"
down_revision: str | None = "a7c2e4f19b30"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PROVIDER = postgresql.ENUM("gmail", "outlook", name="mail_provider", create_type=False)

COPIED = """
    user_id, provider, email, account_id, access_token_enc, refresh_token_enc,
    token_expires_at, needs_reconnect
"""


def upgrade() -> None:
    op.add_column("workspaces", sa.Column("mail_provider", PROVIDER, nullable=True))
    op.execute(
        """
        UPDATE workspaces w SET mail_provider = c.provider
        FROM mail_connections c
        WHERE c.workspace_id = w.id
        """
    )
    op.execute("DELETE FROM mail_connections WHERE refresh_token_enc IS NULL")
    op.execute(
        """
        DELETE FROM mail_connections c
        USING (
            SELECT id, row_number() OVER (
                PARTITION BY user_id, provider
                ORDER BY NOT needs_reconnect DESC,
                         (workspace_id IS NOT NULL) DESC,
                         updated_at DESC
            ) AS rank
            FROM mail_connections
        ) ranked
        WHERE ranked.id = c.id AND ranked.rank > 1
        """
    )
    op.drop_index("uq_mail_connections_next_per_user", table_name="mail_connections")
    op.drop_column("mail_connections", "workspace_id")  # with its FK and unique constraint
    op.create_unique_constraint(
        "uq_mail_connections_user_provider", "mail_connections", ["user_id", "provider"]
    )


def downgrade() -> None:
    op.drop_constraint("uq_mail_connections_user_provider", "mail_connections", type_="unique")
    op.add_column("mail_connections", sa.Column("workspace_id", sa.UUID(), nullable=True))
    op.create_foreign_key(
        "mail_connections_workspace_id_fkey",
        "mail_connections",
        "workspaces",
        ["workspace_id"],
        ["id"],
        ondelete="CASCADE",
    )
    # Each workspace gets its own copy of the connection it reads.
    op.execute(
        f"""
        INSERT INTO mail_connections (workspace_id, {COPIED})
        SELECT w.id, {", ".join(f"c.{col.strip()}" for col in COPIED.split(","))}
        FROM workspaces w
        JOIN mail_connections c ON c.user_id = w.user_id AND c.provider = w.mail_provider
        WHERE c.workspace_id IS NULL
        """
    )
    # The originals wait for the user's next workspace: one per user with a free slot.
    op.execute(
        """
        DELETE FROM mail_connections c
        USING (
            SELECT id, row_number() OVER (
                PARTITION BY user_id ORDER BY updated_at DESC
            ) AS rank
            FROM mail_connections
            WHERE workspace_id IS NULL
        ) ranked
        WHERE ranked.id = c.id
          AND (
            ranked.rank > 1
            OR (SELECT count(*) FROM workspaces w WHERE w.user_id = c.user_id) >= 2
          )
        """
    )
    op.create_unique_constraint(
        "mail_connections_workspace_id_key", "mail_connections", ["workspace_id"]
    )
    op.create_index(
        "uq_mail_connections_next_per_user",
        "mail_connections",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("workspace_id IS NULL"),
    )
    op.drop_column("workspaces", "mail_provider")
