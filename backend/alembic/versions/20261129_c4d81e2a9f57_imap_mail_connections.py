"""IMAP mail connections (any provider, signed in with a password)

Adds `imap` to the `mail_provider` enum and the server settings of an IMAP connection
(`imap_host`, `imap_port`, `imap_security`, `imap_username`). The password is stored
encrypted in `refresh_token_enc` (the long-lived secret's column; see
app/models/connection.py). The downgrade deletes IMAP connections (their workspaces
stay, without a mailbox) and removes the enum value.

Revision ID: c4d81e2a9f57
Revises: a7c2e4f19b30
Create Date: 2026-11-29 14:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c4d81e2a9f57"
down_revision: str | None = "a7c2e4f19b30"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLUMNS = ("imap_host", "imap_port", "imap_security", "imap_username")


def upgrade() -> None:
    # A new enum value cannot be used in the transaction that adds it; nothing here does.
    op.execute("ALTER TYPE mail_provider ADD VALUE IF NOT EXISTS 'imap'")
    op.add_column("mail_connections", sa.Column("imap_host", sa.Text(), nullable=True))
    op.add_column("mail_connections", sa.Column("imap_port", sa.Integer(), nullable=True))
    op.add_column("mail_connections", sa.Column("imap_security", sa.Text(), nullable=True))
    op.add_column("mail_connections", sa.Column("imap_username", sa.Text(), nullable=True))


def downgrade() -> None:
    op.execute("DELETE FROM mail_connections WHERE provider = 'imap'")
    for name in COLUMNS:
        op.drop_column("mail_connections", name)
    op.execute("ALTER TYPE mail_provider RENAME TO mail_provider_old")
    op.execute("CREATE TYPE mail_provider AS ENUM ('gmail', 'outlook')")
    op.execute(
        "ALTER TABLE mail_connections ALTER COLUMN provider TYPE mail_provider "
        "USING provider::text::mail_provider"
    )
    op.execute("DROP TYPE mail_provider_old")
