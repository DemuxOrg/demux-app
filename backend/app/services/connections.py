"""Mail connections: the Gmail or Outlook mailbox each workspace reads.

A user connects a mailbox on the create page *before* the workspace exists: the OAuth
callback saves it as their next connection (`workspace_id` NULL, one per user; a new
one replaces it). Creating a workspace attaches it, so every workspace has its own
connection and its own tokens, isolated from the user's other workspace.

- `save_next`: the OAuth callback for a new workspace.
- `reconnect`: the OAuth callback for an existing workspace. It must be the account the
  workspace already reads (same provider and account id), so a workspace never quietly
  switches to another mailbox; a workspace without a connection may take any.
- `disconnect`: forgets the tokens. A waiting connection is deleted; a workspace's keeps
  its provider and address (shown, and required on reconnect); syncing pauses.
- `open_mailbox`: the Mailbox the worker reads for a connection.

HARD RULE: every query filters by `user_id`; another user's connection is 404.
"""

import uuid
from dataclasses import dataclass

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.crypto import encrypt
from app.auth.oauth import Identity, TokenSet
from app.core.config import settings
from app.core.errors import AppError, NotFoundError
from app.mail.base import Mailbox
from app.models.connection import MailConnection, MailProvider
from app.models.user import User
from app.models.workspace import Workspace


class MailNotConnectedError(AppError):
    status_code = 409
    code = "mail_not_connected"


class ReconnectRequiredError(AppError):
    status_code = 409
    code = "reconnect_required"


class WrongAccountError(AppError):
    status_code = 409
    code = "wrong_account"


class NoRefreshTokenError(AppError):
    status_code = 409
    code = "no_refresh_token"


def usable(conn: MailConnection | None) -> bool:
    """True when the worker can read this connection's mailbox."""
    return conn is not None and bool(conn.refresh_token_enc) and not conn.needs_reconnect


def sample_mailbox() -> bool:
    """Dev only: workspaces without a connection read DEV_FAKE_MAILBOX."""
    return settings.uses_fake_mailbox


def configured_providers() -> list[MailProvider]:
    out = []
    if settings.google_configured:
        out.append(MailProvider.GMAIL)
    if settings.microsoft_configured:
        out.append(MailProvider.OUTLOOK)
    return out


def require_usable(conn: MailConnection | None, action: str) -> None:
    """Raise unless the worker can read this connection (or the dev sample mailbox).
    `action` ends the message ("before creating a workspace", "first")."""
    if conn is None:
        if sample_mailbox():
            return
        raise MailNotConnectedError(f"Connect Gmail or Outlook {action}.")
    label = conn.provider.label
    if not conn.refresh_token_enc:
        raise MailNotConnectedError(f"Connect {label} {action}.")
    if conn.needs_reconnect:
        raise ReconnectRequiredError(f"Reconnect {label} {action}.")


async def list_for_user(session: AsyncSession, user_id: uuid.UUID) -> list[MailConnection]:
    """The user's connections: their workspaces' first (oldest workspace first), then
    the one waiting for their next workspace."""
    rows = await session.scalars(
        select(MailConnection)
        .outerjoin(Workspace, Workspace.id == MailConnection.workspace_id)
        .where(MailConnection.user_id == user_id)
        .order_by(MailConnection.workspace_id.is_(None), Workspace.created_at)
    )
    return list(rows)


async def next_connection(session: AsyncSession, user_id: uuid.UUID) -> MailConnection | None:
    return await session.scalar(
        select(MailConnection).where(
            MailConnection.user_id == user_id, MailConnection.workspace_id.is_(None)
        )
    )


async def for_workspace(
    session: AsyncSession, user_id: uuid.UUID, workspace_id: uuid.UUID
) -> MailConnection | None:
    return await session.scalar(
        select(MailConnection).where(
            MailConnection.user_id == user_id, MailConnection.workspace_id == workspace_id
        )
    )


async def get(session: AsyncSession, user_id: uuid.UUID, connection_id: uuid.UUID):
    conn = await session.scalar(
        select(MailConnection).where(
            MailConnection.id == connection_id, MailConnection.user_id == user_id
        )
    )
    if conn is None:
        raise NotFoundError("Mailbox not found.")
    return conn


async def _lock_user(session: AsyncSession, user_id: uuid.UUID) -> None:
    """Serialize per user with workspace creation, which takes the waiting connection."""
    await session.execute(select(User.id).where(User.id == user_id).with_for_update(key_share=True))


def _store_tokens(conn: MailConnection, identity: Identity, tokens: TokenSet) -> None:
    conn.email = identity.email
    conn.access_token_enc = encrypt(tokens.access_token)
    if tokens.refresh_token:
        conn.refresh_token_enc = encrypt(tokens.refresh_token)
    conn.token_expires_at = tokens.expires_at
    conn.needs_reconnect = False


async def save_next(
    session: AsyncSession,
    user_id: uuid.UUID,
    provider: MailProvider,
    identity: Identity,
    tokens: TokenSet,
) -> MailConnection:
    """The mailbox the user's next workspace will read (replacing any earlier choice)."""
    await _lock_user(session, user_id)
    current = await next_connection(session, user_id)
    if current is not None and (current.provider, current.account_id) == (
        provider,
        identity.account_id,
    ):
        _store_tokens(current, identity, tokens)  # same account again: keep its row
        await session.flush()
        return current
    if not tokens.refresh_token:
        # Without one the worker could read this mailbox for an hour at most.
        raise NoRefreshTokenError(f"{provider.label} did not allow offline access.")
    if current is not None:
        await session.delete(current)
        await session.flush()
    conn = MailConnection(user_id=user_id, provider=provider, account_id=identity.account_id)
    _store_tokens(conn, identity, tokens)
    session.add(conn)
    await session.flush()
    return conn


async def reconnect(
    session: AsyncSession,
    user_id: uuid.UUID,
    workspace_id: uuid.UUID,
    provider: MailProvider,
    identity: Identity,
    tokens: TokenSet,
) -> MailConnection:
    """New tokens for a workspace's mailbox (after it expired or was disconnected)."""
    workspace = await session.scalar(
        select(Workspace.id).where(Workspace.id == workspace_id, Workspace.user_id == user_id)
    )
    if workspace is None:
        raise NotFoundError("Workspace not found.")
    conn = await for_workspace(session, user_id, workspace_id)
    if conn is None:
        if not tokens.refresh_token:
            raise NoRefreshTokenError(f"{provider.label} did not allow offline access.")
        conn = MailConnection(
            user_id=user_id,
            workspace_id=workspace_id,
            provider=provider,
            account_id=identity.account_id,
        )
        session.add(conn)
    elif (conn.provider, conn.account_id) != (provider, identity.account_id):
        raise WrongAccountError(
            f"This workspace reads {conn.email}. Sign in with that {conn.provider.label} "
            "account to reconnect it."
        )
    elif not tokens.refresh_token and not conn.refresh_token_enc:
        raise NoRefreshTokenError(f"{provider.label} did not allow offline access.")
    _store_tokens(conn, identity, tokens)
    await session.flush()
    return conn


async def attach(session: AsyncSession, conn: MailConnection, workspace_id: uuid.UUID) -> None:
    conn.workspace_id = workspace_id
    await session.flush()


async def disconnect(session: AsyncSession, user_id: uuid.UUID, connection_id: uuid.UUID) -> None:
    """Forget a connection's tokens. Nothing is revoked at Google or Microsoft: another
    workspace may read the same account with its own tokens. The user can remove Demux
    at myaccount.google.com/permissions or account.live.com/consent/Manage."""
    conn = await get(session, user_id, connection_id)
    if conn.workspace_id is None:
        await session.execute(delete(MailConnection).where(MailConnection.id == conn.id))
        return
    conn.access_token_enc = None
    conn.refresh_token_enc = None
    conn.token_expires_at = None
    conn.needs_reconnect = False
    await session.flush()


# ------------------------------------------------------------------ worker side


@dataclass(frozen=True)
class ConnectionRef:
    """What the worker needs to open a mailbox (no tokens: they are read when used)."""

    id: uuid.UUID
    provider: MailProvider


def open_mailbox(ref: ConnectionRef | None, session_factory=None) -> Mailbox:
    """The mailbox a connection reads; None is the dev sample mailbox."""
    if ref is None:
        from app.mail.fake import FakeMailbox

        return FakeMailbox.from_file(settings.DEV_FAKE_MAILBOX)
    from app.auth.tokens import ConnectionTokenProvider

    if session_factory is None:
        from app.db.session import SessionLocal

        session_factory = SessionLocal
    tokens = ConnectionTokenProvider(session_factory, ref.id)
    if ref.provider is MailProvider.OUTLOOK:
        from app.mail.outlook import OutlookMailbox

        return OutlookMailbox(tokens)
    from app.mail.gmail import GmailMailbox

    return GmailMailbox(tokens)
