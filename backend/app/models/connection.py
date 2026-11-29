"""`mail_connections` table: the mailbox a workspace reads.

Each workspace reads exactly one mailbox, Gmail, Outlook or any IMAP server, through its
own connection row (its own encrypted tokens or password, Fernet, see
app/auth/crypto.py). Two workspaces of the same Demux account are fully isolated: they
may read two different Gmails, a Gmail and an Outlook, or even the same account twice,
each with its own credentials.

- `workspace_id` NULL: the connection waits for the user's next workspace (connected on
  the create page, before the workspace exists). At most one per user (partial unique
  index); creating a workspace attaches it.
- Deleting the workspace (or the user) deletes its connection.
- `account_id` is the provider's stable account id (Google `sub`, Microsoft user `id`,
  `imap:<username>@<host>` for IMAP): a reconnect must sign in to the same account, so
  a workspace never silently starts reading another mailbox.
- `email` is the mailbox address; it may differ from the Demux login email.
- No tokens (`refresh_token_enc` NULL): disconnected by the user; syncing pauses.
- `needs_reconnect`: the provider rejected the tokens (revoked, expired) or, for IMAP,
  the password.
- IMAP (`provider` imap): the server is `imap_host` / `imap_port` / `imap_security`
  (`ssl` or `starttls`) and the login `imap_username`. The password is the long-lived
  secret, so it is stored where OAuth keeps the refresh token (`password_enc` is the
  same column): "connected", disconnecting and the worker's checks work unchanged.
  There is no access token.

The tokens and the password never leave the backend.
"""

import enum
import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Enum, ForeignKey, Index, Integer, Text, false, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, synonym

from app.db.base import Base, IdMixin, TimestampMixin


class MailProvider(enum.StrEnum):
    GMAIL = "gmail"
    OUTLOOK = "outlook"
    IMAP = "imap"

    @property
    def label(self) -> str:
        return {"gmail": "Gmail", "outlook": "Outlook", "imap": "IMAP"}[self.value]

    @property
    def oauth(self) -> bool:
        return self is not MailProvider.IMAP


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
    imap_host: Mapped[str | None] = mapped_column(Text, nullable=True)
    imap_port: Mapped[int | None] = mapped_column(Integer, nullable=True)
    imap_security: Mapped[str | None] = mapped_column(Text, nullable=True)
    imap_username: Mapped[str | None] = mapped_column(Text, nullable=True)
    # IMAP: the encrypted password, in the refresh token's column (see the docstring).
    password_enc = synonym("refresh_token_enc")
