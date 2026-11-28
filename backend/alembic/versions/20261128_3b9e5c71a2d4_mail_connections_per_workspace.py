"""mail connections per workspace (Gmail or Outlook)

Each workspace now reads its own mailbox through a `mail_connections` row, instead of
the one Gmail stored on `users`. Data is carried over:

- every existing workspace of a user with a Gmail gets its own copy of that Gmail's
  connection (Google refresh tokens are not rotated, so copies stay valid);
- a user with a Gmail and a free workspace slot also gets one waiting for their next
  workspace, so they can create it without connecting again.

Then the Gmail columns leave `users`. The downgrade puts one Gmail per user back
(preferring the waiting connection, then the most recently updated) and drops Outlook
connections.

Revision ID: 3b9e5c71a2d4
Revises: 6f1bbdc0185e
Create Date: 2026-11-28 23:30:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "3b9e5c71a2d4"
down_revision: str | None = "6f1bbdc0185e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

GMAIL_COLUMNS = (
    "gmail_email",
    "google_sub",
    "access_token_enc",
    "refresh_token_enc",
    "token_expires_at",
    "needs_reconnect",
)


def upgrade() -> None:
    op.create_table(
        "mail_connections",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("workspace_id", sa.UUID(), nullable=True),
        sa.Column(
            "provider",
            postgresql.ENUM("gmail", "outlook", name="mail_provider"),
            nullable=False,
        ),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.Column("access_token_enc", sa.Text(), nullable=True),
        sa.Column("refresh_token_enc", sa.Text(), nullable=True),
        sa.Column("token_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("needs_reconnect", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("workspace_id"),
    )
    op.create_index(op.f("ix_mail_connections_user_id"), "mail_connections", ["user_id"])
    op.create_index(
        "uq_mail_connections_next_per_user",
        "mail_connections",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("workspace_id IS NULL"),
    )

    copied = """
        u.gmail_email, COALESCE(u.google_sub, ''), u.access_token_enc,
        u.refresh_token_enc, u.token_expires_at, u.needs_reconnect
    """
    columns = """
        user_id, workspace_id, provider, email, account_id, access_token_enc,
        refresh_token_enc, token_expires_at, needs_reconnect
    """
    op.execute(
        f"""
        INSERT INTO mail_connections ({columns})
        SELECT w.user_id, w.id, 'gmail', {copied}
        FROM workspaces w JOIN users u ON u.id = w.user_id
        WHERE u.gmail_email IS NOT NULL
        """
    )
    op.execute(
        f"""
        INSERT INTO mail_connections ({columns})
        SELECT u.id, NULL, 'gmail', {copied}
        FROM users u
        WHERE u.gmail_email IS NOT NULL
          AND (SELECT count(*) FROM workspaces w WHERE w.user_id = u.id) < 2
        """
    )
    for column in GMAIL_COLUMNS:
        op.drop_column("users", column)


def downgrade() -> None:
    op.add_column("users", sa.Column("gmail_email", sa.Text(), nullable=True))
    op.add_column("users", sa.Column("google_sub", sa.Text(), nullable=True))
    op.add_column("users", sa.Column("access_token_enc", sa.Text(), nullable=True))
    op.add_column("users", sa.Column("refresh_token_enc", sa.Text(), nullable=True))
    op.add_column("users", sa.Column("token_expires_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "users",
        sa.Column("needs_reconnect", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.execute(
        """
        UPDATE users u SET
            gmail_email = c.email,
            google_sub = NULLIF(c.account_id, ''),
            access_token_enc = c.access_token_enc,
            refresh_token_enc = c.refresh_token_enc,
            token_expires_at = c.token_expires_at,
            needs_reconnect = c.needs_reconnect
        FROM (
            SELECT DISTINCT ON (user_id) *
            FROM mail_connections
            WHERE provider = 'gmail' AND refresh_token_enc IS NOT NULL
            ORDER BY user_id, (workspace_id IS NULL) DESC, updated_at DESC
        ) c
        WHERE c.user_id = u.id
        """
    )
    op.drop_index("uq_mail_connections_next_per_user", table_name="mail_connections")
    op.drop_index(op.f("ix_mail_connections_user_id"), table_name="mail_connections")
    op.drop_table("mail_connections")
    postgresql.ENUM(name="mail_provider").drop(op.get_bind(), checkfirst=True)
