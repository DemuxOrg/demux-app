"""`mail_connections` table: the inboxes a user connected, Gmail and/or Outlook.

Connections belong to the Demux account, not to a workspace: a user connects Gmail,
Outlook or both once (address and tokens encrypted with the user's key, AES-256-GCM,
see app/core/crypto.py), and each
workspace reads one of them (`workspaces.mail_provider`). Deleting a workspace keeps
the connection; two workspaces may read the same inbox.

- At most one connection per provider per user (`uq_mail_connections_user_provider`).
- `account_id` is the provider's stable account id (Google `sub`, Microsoft user `id`):
  reconnecting an inbox that workspaces read must sign in to the same account, so they
  never silently start reading another mailbox. To switch account, the user
  disconnects (the row is deleted) and connects again.
- `email` is the mailbox address; it may differ from the Demux login email.
- `needs_reconnect`: the provider rejected the tokens (revoked, expired).
- Deleting the user deletes their connections.

The tokens never leave the backend.
"""

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    LargeBinary,
    Text,
    UniqueConstraint,
    false,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.crypto import SealedField, sealed
from app.db.base import Base, IdMixin, TimestampMixin

CONNECTION_EMAIL = SealedField("mail_connections.email", "text", "user")
CONNECTION_ACCESS_TOKEN = SealedField("mail_connections.access_token", "text", "user")
CONNECTION_REFRESH_TOKEN = SealedField("mail_connections.refresh_token", "text", "user")


class MailProvider(enum.StrEnum):
    GMAIL = "gmail"
    OUTLOOK = "outlook"

    @property
    def label(self) -> str:
        return "Gmail" if self is MailProvider.GMAIL else "Outlook"


# One Postgres type, shared by `mail_connections.provider` and `workspaces.mail_provider`.
MAIL_PROVIDER_ENUM = Enum(
    MailProvider, name="mail_provider", values_callable=lambda e: [m.value for m in e]
)


class MailConnection(IdMixin, TimestampMixin, Base):
    __tablename__ = "mail_connections"
    __table_args__ = (
        UniqueConstraint("user_id", "provider", name="uq_mail_connections_user_provider"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    provider: Mapped[MailProvider] = mapped_column(MAIL_PROVIDER_ENUM, nullable=False)
    email_enc: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    email = sealed(CONNECTION_EMAIL, column="email_enc", owner="user_id", default=str)
    account_id: Mapped[str] = mapped_column(Text, nullable=False)
    access_token_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    access_token = sealed(CONNECTION_ACCESS_TOKEN, column="access_token_enc", owner="user_id")
    refresh_token_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    refresh_token = sealed(CONNECTION_REFRESH_TOKEN, column="refresh_token_enc", owner="user_id")
    token_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    needs_reconnect: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
