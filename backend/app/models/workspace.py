"""`workspaces` table.

Responsible for the Workspace model: the user's prompt plus the three things the agent
edits — `app_html` (the generated interface), `data` (records by type, see the build
spec §2.1) and `guide` (the agent's own notes). `config` holds `{"queries": [...]}`.
`palette` is the look the user picked for the app (frontend/theme.md §10.3).
`mail_provider` is the user's inbox it reads (their Gmail or Outlook connection,
app/models/connection.py); NULL only in dev, for the sample mailbox.
Deleting a user cascades to their workspaces.

`workspace_creations` keeps one row per workspace a user created, even after it is
deleted: the monthly allowance of new workspaces counts them (app/services/workspaces.py).
`workspace_allowance_grants` holds the extra ones support gave for a month (/admin).
"""

import enum
import secrets
import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import Date, DateTime, Enum, ForeignKey, Index, Integer, Text, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, IdMixin, TimestampMixin
from app.models.connection import MAIL_PROVIDER_ENUM, MailProvider

SHORT_ID_ALPHABET = "abcdefghijklmnopqrstuvwxyz0123456789"
SHORT_ID_LENGTH = 8


def new_short_id() -> str:
    """The workspace's id in its URL (`/workspaces/<name>-<short_id>`): 8 random
    lowercase letters and digits, unique across all workspaces."""
    return "".join(secrets.choice(SHORT_ID_ALPHABET) for _ in range(SHORT_ID_LENGTH))


def provisional_name(prompt: str) -> str:
    """The name a workspace gets at creation, until the design phase names it."""
    return prompt.strip()[:60].strip() or "Workspace"


class WorkspaceStatus(enum.StrEnum):
    DRAFT = "draft"
    BUILDING = "building"
    READY = "ready"
    FAILED = "failed"


class Workspace(IdMixin, TimestampMixin, Base):
    __tablename__ = "workspaces"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    # In the URL instead of the UUID; the name before it is cosmetic (frontend).
    short_id: Mapped[str] = mapped_column(Text, unique=True, nullable=False, default=new_short_id)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    prompt: Mapped[str] = mapped_column(Text, nullable=False)
    config: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    status: Mapped[WorkspaceStatus] = mapped_column(
        Enum(
            WorkspaceStatus,
            name="workspace_status",
            values_callable=lambda e: [m.value for m in e],
        ),
        nullable=False,
        default=WorkspaceStatus.DRAFT,
        server_default=WorkspaceStatus.DRAFT.value,
    )
    last_refreshed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    guide: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    app_html: Mapped[str | None] = mapped_column(Text, nullable=True)
    data: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    data_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    app_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    # One of app/agent/palettes.py, chosen while the workspace is built (Undo leaves it alone).
    palette: Mapped[str] = mapped_column(
        Text, nullable=False, default="violet", server_default="violet"
    )
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Which of the user's connected inboxes it reads; it stays set while that inbox is
    # disconnected (syncing pauses until the user connects it again).
    mail_provider: Mapped[MailProvider | None] = mapped_column(MAIL_PROVIDER_ENUM, nullable=True)


class WorkspaceCreation(IdMixin, TimestampMixin, Base):
    """A workspace the user created (`created_at`), kept when the workspace is deleted."""

    __tablename__ = "workspace_creations"
    __table_args__ = (Index("ix_workspace_creations_user_created", "user_id", "created_at"),)

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    # No foreign key: the row outlives the workspace.
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)


class WorkspaceAllowanceGrant(IdMixin, TimestampMixin, Base):
    """Extra new workspaces an admin gave a user for one month (/admin/users/[id]).
    One row per grant, so the history stays; the month's extras add up."""

    __tablename__ = "workspace_allowance_grants"
    __table_args__ = (Index("ix_workspace_allowance_grants_user_month", "user_id", "month"),)

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    month: Mapped[date] = mapped_column(Date, nullable=False)  # its first day (UTC)
    extra: Mapped[int] = mapped_column(Integer, nullable=False)
    granted_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
