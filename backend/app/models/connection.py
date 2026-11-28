"""`mail_connections` table: the mailbox a workspace reads.

Each workspace reads exactly one mailbox, Gmail or Outlook, through its own connection
row (its own encrypted tokens, Fernet, see app/auth/crypto.py). Two workspaces of the
same Demux account are fully isolated: they may read two different Gmails, a Gmail and
an Outlook, or even the same account twice, each with its own tokens.

- `workspace_id` NULL: the connection waits for the user's next workspace (connected on
  the create page, before the workspace exists). At most one per user (partial unique
  index); creating a workspace attaches it.
- Deleting the workspace (or the user) deletes its connection.
- `account_id` is the provider's stable account id (Google `sub`, Microsoft user `id`):
  a reconnect must sign in to the same account, so a workspace never silently starts
  reading another mailbox.
- `email` is the mailbox address; it may differ from the Demux login email.
- No tokens (`refresh_token_enc` NULL): disconnected by the user; syncing pauses.
- `needs_reconnect`: the provider rejected the tokens (revoked, expired).

The tokens never leave the backend.
"""

import enum
import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Enum, ForeignKey, Index, Text, false, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, IdMixin, TimestampMixin


class MailProvider(enum.StrEnum):
    GMAIL = "gmail"
    OUTLOOK = "outlook"

    @property
    def label(self) -> str:
        return "Gmail" if self is MailProvider.GMAIL else "Outlook"


class MailConnection(IdMixin, TimestampMixin, Base):
    __tablename__ = "mail_connections"
    __table_args__ = (
        Index(
            "uq_mail_connections_next_per_user",
            "user_id",
            unique=True,
            postgresql_where=text("workspace_id IS NULL"),
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        unique=True,
        nullable=True,
    )
    provider: Mapped[MailProvider] = mapped_column(
        Enum(MailProvider, name="mail_provider", values_callable=lambda e: [m.value for m in e]),
        nullable=False,
    )
    email: Mapped[str] = mapped_column(Text, nullable=False)
    account_id: Mapped[str] = mapped_column(Text, nullable=False)
    access_token_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    refresh_token_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    token_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    needs_reconnect: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
