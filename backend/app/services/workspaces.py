"""Workspace business logic.

Responsible for everything that can be done with workspaces: list, create (enforcing
the MVP limit of 2 per user, choosing the inbox it reads, and enqueuing the build),
get, rename, delete, rebuild. Routes call these functions and stay thin.

Each workspace reads one of the user's connected inboxes, Gmail or Outlook
(`mail_provider`, app/services/connections.py). With both connected, creating one
must say which; deleting one keeps the connection.

HARD RULE: every query filters by `user_id`. A workspace owned by someone else is
reported as "not found" so its existence is never leaked.
"""

import uuid

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.look import build_look_input
from app.core.errors import ConflictError, NotFoundError
from app.models.connection import MailProvider
from app.models.run import ProcessedMessage, RunKind
from app.models.user import User
from app.models.workspace import Workspace, WorkspaceStatus, provisional_name
from app.services import connections, runs

MAX_WORKSPACES_PER_USER = 2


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
) -> Workspace:
    """`provider`: which of the user's inboxes the workspace reads. Optional while only
    one is connected; with both, required (`choose_inbox`)."""
    # Serialize creates per user so concurrent requests can't all pass the limit check.
    await session.execute(select(User.id).where(User.id == user_id).with_for_update(key_share=True))
    count = await session.scalar(
        select(func.count()).select_from(Workspace).where(Workspace.user_id == user_id)
    )
    if (count or 0) >= MAX_WORKSPACES_PER_USER:
        raise ConflictError(
            f"Workspace limit reached: you can have at most {MAX_WORKSPACES_PER_USER} workspaces."
        )
    provider = await connections.choose(session, user_id, provider)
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
    session: AsyncSession, user_id: uuid.UUID, workspace_id: uuid.UUID
) -> Workspace:
    """'Try again' after a failed build: reset content and enqueue a new build."""
    workspace = await get_workspace(session, user_id, workspace_id)
    await require_mailbox(session, workspace, "first")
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
