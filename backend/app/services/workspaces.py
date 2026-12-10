"""Workspace business logic.

Responsible for everything that can be done with workspaces: list, create (enforcing
the MVP limit of 2 per user and the monthly allowance, choosing the inbox it reads, and
enqueuing the build), get, rename, delete, rebuild. Routes call these functions and
stay thin.

Monthly allowance: at most 5 new workspaces per calendar month (UTC), counted from
`workspace_creations`, which keeps a row for every workspace created, deleted or not,
so deleting and creating again can't go around it. Past it, creating answers 409
`monthly_limit_reached` pointing at support@usedemux.com. Support can then give extra
for the current month from /admin (`give_extra`, `workspace_allowance_grants`); the
next month starts at 5 again.

Each workspace reads one of the user's connected inboxes, Gmail or Outlook
(`mail_provider`, app/services/connections.py). With both connected, creating one
must say which; deleting one keeps the connection.

HARD RULE: every query filters by `user_id`. A workspace owned by someone else is
reported as "not found" so its existence is never leaked.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.look import build_look_input
from app.core.errors import AppError, ConflictError, NotFoundError
from app.models.connection import MailProvider
from app.models.run import ProcessedMessage, Run, RunKind
from app.models.user import User
from app.models.workspace import (
    Workspace,
    WorkspaceAllowanceGrant,
    WorkspaceCreation,
    WorkspaceStatus,
    provisional_name,
)
from app.services import connections, runs

MAX_WORKSPACES_PER_USER = 2
NEW_WORKSPACES_PER_MONTH = 5
SUPPORT_EMAIL = "support@usedemux.com"


class MonthlyLimitError(AppError):
    status_code = 409
    code = "monthly_limit_reached"


@dataclass(frozen=True)
class MonthlyAllowance:
    limit: int  # NEW_WORKSPACES_PER_MONTH plus `extra`
    used: int  # workspaces created this month, deleted ones included
    resets_at: datetime  # the 1st of next month, 00:00 UTC
    extra: int = 0  # given by support for this month

    @property
    def remaining(self) -> int:
        return max(0, self.limit - self.used)


def month_bounds(now: datetime) -> tuple[datetime, datetime]:
    """The calendar month (UTC) containing `now`: its first instant and the next's."""
    start = now.astimezone(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if start.month == 12:
        return start, start.replace(year=start.year + 1, month=1)
    return start, start.replace(month=start.month + 1)


async def monthly_allowance(
    session: AsyncSession, user_id: uuid.UUID, now: datetime | None = None
) -> MonthlyAllowance:
    start, end = month_bounds(now or datetime.now(UTC))
    used = await session.scalar(
        select(func.count())
        .select_from(WorkspaceCreation)
        .where(
            WorkspaceCreation.user_id == user_id,
            WorkspaceCreation.created_at >= start,
            WorkspaceCreation.created_at < end,
        )
    )
    extra = await session.scalar(
        select(func.coalesce(func.sum(WorkspaceAllowanceGrant.extra), 0)).where(
            WorkspaceAllowanceGrant.user_id == user_id,
            WorkspaceAllowanceGrant.month == start.date(),
        )
    )
    return MonthlyAllowance(NEW_WORKSPACES_PER_MONTH + (extra or 0), used or 0, end, extra or 0)


async def give_extra(
    session: AsyncSession,
    user_id: uuid.UUID,
    extra: int,
    granted_by: uuid.UUID | None,
    now: datetime | None = None,
) -> MonthlyAllowance:
    """Support (an admin) lets the user create `extra` more workspaces this month."""
    now = now or datetime.now(UTC)
    start, _ = month_bounds(now)
    session.add(
        WorkspaceAllowanceGrant(
            user_id=user_id, month=start.date(), extra=extra, granted_by=granted_by
        )
    )
    await session.flush()
    return await monthly_allowance(session, user_id, now)


async def list_workspaces(session: AsyncSession, user_id: uuid.UUID) -> list[Workspace]:
    result = await session.scalars(
        select(Workspace).where(Workspace.user_id == user_id).order_by(Workspace.created_at)
    )
    return list(result)


def record_counts(workspace: Workspace) -> dict[str, int]:
    return {t: len(r) for t, r in (workspace.data or {}).items() if isinstance(r, dict)}


async def create_workspace(
    session: AsyncSession,
    user_id: uuid.UUID,
    prompt: str,
    name: str | None = None,
    *,
    provider: MailProvider | None = None,
    enqueue_build: bool = True,
    session_factory=None,
) -> Workspace:
    """`provider`: which of the user's inboxes the workspace reads. Optional while only
    one is connected; with both, required (`choose_inbox`). Before a build, the inbox's
    grant is checked with the provider (`connections.check_alive`; `session_factory` for
    its own short sessions, tests pass theirs)."""
    # Serialize creates per user so concurrent requests can't all pass the limit check.
    await session.execute(select(User.id).where(User.id == user_id).with_for_update(key_share=True))
    count = await session.scalar(
        select(func.count()).select_from(Workspace).where(Workspace.user_id == user_id)
    )
    if (count or 0) >= MAX_WORKSPACES_PER_USER:
        raise ConflictError(
            f"Workspace limit reached: you can have at most {MAX_WORKSPACES_PER_USER} workspaces."
        )
    allowance = await monthly_allowance(session, user_id)
    if allowance.remaining == 0:
        raise MonthlyLimitError(
            f"You've created {allowance.used} workspaces this month. Need another one "
            f"sooner? Email {SUPPORT_EMAIL}."
        )
    provider = await connections.choose(session, user_id, provider)
    if enqueue_build:
        await connections.check_alive(
            await connections.for_provider(session, user_id, provider),
            provider,
            "before creating a workspace",
            session_factory,
        )
    prompt = prompt.strip()
    workspace = Workspace(
        user_id=user_id,
        # Replaced by a short AI-chosen name during the build (`set_name`), unless the
        # user renames it first.
        name=(name or "").strip() or provisional_name(prompt),
        prompt=prompt,
        status=WorkspaceStatus.BUILDING if enqueue_build else WorkspaceStatus.DRAFT,
        mail_provider=provider,
    )
    session.add(workspace)
    await session.flush()
    session.add(WorkspaceCreation(user_id=user_id, workspace_id=workspace.id))
    if enqueue_build:
        await runs.enqueue(session, workspace.id, RunKind.BUILD, build_look_input(prompt))
    await session.refresh(workspace)
    return workspace


async def resolve_ref(session: AsyncSession, user_id: uuid.UUID, ref: str) -> uuid.UUID:
    """The workspace id a URL refers to: its UUID (older links) or its `short_id`.
    Another user's short id is not found, like an unknown one."""
    try:
        return uuid.UUID(ref)
    except ValueError:
        pass
    workspace_id = await session.scalar(
        select(Workspace.id).where(Workspace.short_id == ref, Workspace.user_id == user_id)
    )
    if workspace_id is None:
        raise NotFoundError("Workspace not found.")
    return workspace_id


async def get_workspace(
    session: AsyncSession, user_id: uuid.UUID, workspace_id: uuid.UUID
) -> Workspace:
    workspace = await session.scalar(
        select(Workspace).where(Workspace.id == workspace_id, Workspace.user_id == user_id)
    )
    if workspace is None:
        raise NotFoundError("Workspace not found.")
    return workspace


@dataclass(frozen=True)
class Pulse:
    """What an open workspace page polls to notice a change (scalars only)."""

    status: WorkspaceStatus
    data_version: int
    app_version: int
    last_synced_at: datetime | None
    active_run_id: uuid.UUID | None


async def pulse(session: AsyncSession, user_id: uuid.UUID, workspace_id: uuid.UUID) -> Pulse:
    """The workspace's versions and its active run, without loading its data or app."""
    row = (
        await session.execute(
            select(
                Workspace.status,
                Workspace.data_version,
                Workspace.app_version,
                Workspace.last_synced_at,
            ).where(Workspace.id == workspace_id, Workspace.user_id == user_id)
        )
    ).one_or_none()
    if row is None:
        raise NotFoundError("Workspace not found.")
    active = await session.scalar(
        select(Run.id)
        .where(Run.workspace_id == workspace_id, Run.status.in_(runs.ACTIVE))
        .order_by(Run.created_at)
        .limit(1)
    )
    return Pulse(*row, active_run_id=active)


async def rename_workspace(
    session: AsyncSession, user_id: uuid.UUID, workspace_id: uuid.UUID, name: str
) -> Workspace:
    workspace = await get_workspace(session, user_id, workspace_id)
    workspace.name = name.strip()
    await session.flush()
    await session.refresh(workspace)
    return workspace


async def delete_workspace(
    session: AsyncSession, user_id: uuid.UUID, workspace_id: uuid.UUID
) -> None:
    workspace = await get_workspace(session, user_id, workspace_id)
    await session.delete(workspace)
    await session.flush()


async def require_mailbox(session: AsyncSession, workspace: Workspace, action: str) -> None:
    """Raise unless the worker can read this workspace's inbox."""
    connections.require_usable(
        await connections.for_workspace(session, workspace), workspace.mail_provider, action
    )


async def rebuild_workspace(
    session: AsyncSession, user_id: uuid.UUID, workspace_id: uuid.UUID, session_factory=None
) -> Workspace:
    """'Try again' after a failed build: reset content and enqueue a new build."""
    workspace = await get_workspace(session, user_id, workspace_id)
    await require_mailbox(session, workspace, "first")
    await connections.check_alive(
        await connections.for_workspace(session, workspace),
        workspace.mail_provider,
        "first",
        session_factory,
    )
    await runs.enqueue(session, workspace.id, RunKind.BUILD, build_look_input(workspace.prompt))
    workspace.status = WorkspaceStatus.BUILDING
    workspace.last_error = None
    workspace.data = {}
    workspace.guide = ""
    workspace.config = {}
    workspace.app_html = None
    workspace.data_version += 1
    workspace.app_version += 1
    await session.execute(
        delete(ProcessedMessage).where(ProcessedMessage.workspace_id == workspace.id)
    )
    await session.flush()
    await session.refresh(workspace)
    return workspace
