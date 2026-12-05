"""Agent runs and everything they leave behind.

- `runs`: one agent job on a workspace (`build`, `sync`, `edit`), claimed by the worker.
- `changes`: one record created/updated/deleted by a run, with before/after.
- `snapshots`: workspace state taken at the start of every run that may write (undo).
- `processed_messages`: which Gmail messages a workspace has already processed.

All of these hang off `workspaces`; user scoping goes through `workspaces.user_id`.

Encrypted with the workspace's key (app/core/crypto.py): a run's input (edit messages,
setup questions and answers), events, summary and error; a change's record type, id,
before and after; a snapshot's data, guide, app and config. Message and thread ids
(`processed_messages`, `changes.source_message_ids`) are the provider's opaque ids and
stay in clear: without the inbox's tokens (encrypted) they open nothing.
"""

import enum
import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    Text,
    false,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.crypto import SealedField, sealed
from app.db.base import Base, IdMixin

RUN_INPUT = SealedField("runs.input", "json", "workspace")
RUN_EVENTS = SealedField("runs.events", "json", "workspace")
RUN_SUMMARY = SealedField("runs.summary", "text", "workspace")
RUN_ERROR = SealedField("runs.error", "text", "workspace")
CHANGE_RECORD_TYPE = SealedField("changes.record_type", "text", "workspace")
CHANGE_RECORD_ID = SealedField("changes.record_id", "text", "workspace")
CHANGE_BEFORE = SealedField("changes.before", "json", "workspace")
CHANGE_AFTER = SealedField("changes.after", "json", "workspace")
SNAPSHOT_DATA = SealedField("snapshots.data", "json", "workspace")
SNAPSHOT_GUIDE = SealedField("snapshots.guide", "text", "workspace")
SNAPSHOT_APP_HTML = SealedField("snapshots.app_html", "text", "workspace")
SNAPSHOT_CONFIG = SealedField("snapshots.config", "json", "workspace")


class RunKind(enum.StrEnum):
    BUILD = "build"
    SYNC = "sync"
    EDIT = "edit"


class RunStatus(enum.StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


def _enum(e: type[enum.Enum], name: str) -> Enum:
    return Enum(e, name=name, values_callable=lambda x: [m.value for m in x])


class Run(IdMixin, Base):
    __tablename__ = "runs"
    __table_args__ = (
        Index("ix_runs_status_created_at", "status", "created_at"),
        Index("ix_runs_created_at", "created_at"),  # admin overview by date range
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    kind: Mapped[RunKind] = mapped_column(_enum(RunKind, "run_kind"), nullable=False)
    status: Mapped[RunStatus] = mapped_column(
        _enum(RunStatus, "run_status"), nullable=False, default=RunStatus.QUEUED
    )
    input_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    input = sealed(RUN_INPUT, column="input_enc", owner="workspace_id", default=dict)
    events_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    events = sealed(RUN_EVENTS, column="events_enc", owner="workspace_id", default=list)
    summary_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    summary = sealed(RUN_SUMMARY, column="summary_enc", owner="workspace_id")
    # A sync that found nothing (summary "No new emails"): kept in clear so such runs can
    # be pruned and skipped in SQL.
    no_new_emails: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    error_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    error = sealed(RUN_ERROR, column="error_enc", owner="workspace_id")
    input_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    output_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    cost_usd: Mapped[Decimal] = mapped_column(
        Numeric(12, 6), nullable=False, default=0, server_default="0"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Change(IdMixin, Base):
    __tablename__ = "changes"
    __table_args__ = (Index("ix_changes_workspace_created", "workspace_id", "created_at"),)

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("runs.id", ondelete="SET NULL"), nullable=True
    )
    record_type_enc: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    record_type = sealed(
        CHANGE_RECORD_TYPE, column="record_type_enc", owner="workspace_id", default=str
    )
    record_id_enc: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    record_id = sealed(CHANGE_RECORD_ID, column="record_id_enc", owner="workspace_id", default=str)
    op: Mapped[str] = mapped_column(Text, nullable=False)  # create | update | delete
    before_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    before = sealed(CHANGE_BEFORE, column="before_enc", owner="workspace_id")
    after_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    after = sealed(CHANGE_AFTER, column="after_enc", owner="workspace_id")
    source_message_ids: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, default=list, server_default=text("'{}'")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.clock_timestamp(), nullable=False
    )


class Snapshot(IdMixin, Base):
    __tablename__ = "snapshots"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("runs.id", ondelete="SET NULL"), nullable=True
    )
    data_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    data = sealed(SNAPSHOT_DATA, column="data_enc", owner="workspace_id", default=dict)
    guide_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    guide = sealed(SNAPSHOT_GUIDE, column="guide_enc", owner="workspace_id", default=str)
    app_html_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    app_html = sealed(SNAPSHOT_APP_HTML, column="app_html_enc", owner="workspace_id")
    config_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    config = sealed(SNAPSHOT_CONFIG, column="config_enc", owner="workspace_id", default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.clock_timestamp(), nullable=False
    )


class ProcessedMessage(Base):
    __tablename__ = "processed_messages"
    # Admin: emails processed per workspace per day.
    __table_args__ = (
        Index("ix_processed_messages_workspace_created", "workspace_id", "created_at"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    message_id: Mapped[str] = mapped_column(Text, primary_key=True)
    thread_id: Mapped[str] = mapped_column(Text, nullable=False)
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("runs.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
