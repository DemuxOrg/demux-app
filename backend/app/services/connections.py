"""Mail connections: the Gmail and/or Outlook inboxes a user connected to Demux.

Connections belong to the account, at most one per provider: the user connects Gmail,
Outlook or both once, and each workspace reads one of them (`Workspace.mail_provider`,
chosen when it is created). Deleting a workspace keeps the connection.

- `save`: the OAuth callback. A provider not connected yet takes any account. One
  already connected must be the same account again while a workspace reads it, so a
  workspace never quietly switches mailbox; to switch, the user disconnects it first.
- `choose`: which inbox a new workspace reads. Asked only when both are connected.
- `disconnect`: deletes the connection and its tokens. The workspaces that read it stay
  and pause until that provider is connected again.
- `open_mailbox`: the Mailbox the worker reads for a connection.

HARD RULE: every query filters by `user_id`; another user's connection is 404.
"""

import uuid
from dataclasses import dataclass

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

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


class ChooseInboxError(AppError):
    status_code = 409
    code = "choose_inbox"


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
    """Dev only: workspaces without an inbox (`mail_provider` NULL) read DEV_FAKE_MAILBOX."""
    return settings.uses_fake_mailbox


def configured_providers() -> list[MailProvider]:
    out = []
    if settings.google_configured:
        out.append(MailProvider.GMAIL)
    if settings.microsoft_configured:
        out.append(MailProvider.OUTLOOK)
    return out


def require_usable(conn: MailConnection | None, provider: MailProvider | None, action: str) -> None:
    """Raise unless the worker can read `provider`'s inbox (`conn`, the user's connection
    for it), or the dev sample mailbox when `provider` is None. `action` ends the message
    ("before creating a workspace", "first")."""
    if provider is None:
        if sample_mailbox():
            return
        raise MailNotConnectedError(f"Connect Gmail or Outlook {action}.")
    if conn is None or not conn.refresh_token_enc:
        raise MailNotConnectedError(f"Connect {provider.label} {action}.")
    if conn.needs_reconnect:
        raise ReconnectRequiredError(f"Reconnect {provider.label} {action}.")


async def list_for_user(session: AsyncSession, user_id: uuid.UUID) -> list[MailConnection]:
    """The user's connections, Gmail first."""
    rows = await session.scalars(select(MailConnection).where(MailConnection.user_id == user_id))
    return sorted(rows, key=lambda c: list(MailProvider).index(c.provider))


async def for_provider(
    session: AsyncSession, user_id: uuid.UUID, provider: MailProvider | None
) -> MailConnection | None:
    if provider is None:
        return None
    return await session.scalar(
        select(MailConnection).where(
            MailConnection.user_id == user_id, MailConnection.provider == provider
        )
    )


async def for_workspace(session: AsyncSession, workspace: Workspace) -> MailConnection | None:
    """The connection a workspace reads; None while its provider isn't connected (or in
    dev, for the sample mailbox)."""
    return await for_provider(session, workspace.user_id, workspace.mail_provider)


async def get(session: AsyncSession, user_id: uuid.UUID, connection_id: uuid.UUID):
    conn = await session.scalar(
        select(MailConnection).where(
            MailConnection.id == connection_id, MailConnection.user_id == user_id
        )
    )
    if conn is None:
        raise NotFoundError("Mailbox not found.")
    return conn


async def find_by_address(session: AsyncSession, address: str) -> MailConnection | None:
    """Dev tools only (agent CLI, mail smoke test): a readable connection by its inbox
    address, newest first. Addresses are encrypted, so every readable connection is
    decrypted and compared; never use this on a request path."""
    conns = await session.scalars(
        select(MailConnection)
        .where(MailConnection.refresh_token_enc.is_not(None))
        .order_by(MailConnection.needs_reconnect, MailConnection.updated_at.desc())
    )
    wanted = address.strip().lower()
    return next((c for c in conns if c.email.lower() == wanted), None)


async def workspace_names(
    session: AsyncSession, user_id: uuid.UUID
) -> dict[MailProvider, list[str]]:
    """The names of the user's workspaces reading each provider, oldest first."""
    rows = await session.scalars(
        select(Workspace)
        .options(load_only(Workspace.mail_provider, Workspace.name_enc))
        .where(Workspace.user_id == user_id, Workspace.mail_provider.is_not(None))
        .order_by(Workspace.created_at)
    )
    out: dict[MailProvider, list[str]] = {}
    for w in rows:
        assert w.mail_provider is not None
        out.setdefault(w.mail_provider, []).append(w.name)
    return out


async def choose(
    session: AsyncSession, user_id: uuid.UUID, provider: MailProvider | None
) -> MailProvider | None:
    """The inbox a new workspace reads: `provider` if given, else the user's only one.
    With both connected the user must choose. None: the dev sample mailbox."""
    action = "before creating a workspace"
    if provider is None:
        conns = await list_for_user(session, user_id)
        if len(conns) > 1:
            raise ChooseInboxError("Choose Gmail or Outlook for this workspace.")
        if not conns:
            require_usable(None, None, action)
            return None
        provider = conns[0].provider
    require_usable(await for_provider(session, user_id, provider), provider, action)
    return provider


async def _lock_user(session: AsyncSession, user_id: uuid.UUID) -> None:
    """Serialize per user: two callbacks for the same provider, or a callback and a
    workspace creation."""
    await session.execute(select(User.id).where(User.id == user_id).with_for_update(key_share=True))


def _store_tokens(conn: MailConnection, identity: Identity, tokens: TokenSet) -> None:
    conn.email = identity.email
    conn.access_token = tokens.access_token
    if tokens.refresh_token:
        conn.refresh_token = tokens.refresh_token
    conn.token_expires_at = tokens.expires_at
    conn.needs_reconnect = False


async def save(
    session: AsyncSession,
    user_id: uuid.UUID,
    provider: MailProvider,
    identity: Identity,
    tokens: TokenSet,
) -> MailConnection:
    """Connect (or reconnect) the user's `provider` inbox."""
    await _lock_user(session, user_id)
    conn = await for_provider(session, user_id, provider)
    same = conn is not None and conn.account_id == identity.account_id
    if conn is not None and not same:
        in_use = await session.scalar(
            select(Workspace.id)
            .where(Workspace.user_id == user_id, Workspace.mail_provider == provider)
            .limit(1)
        )
        if in_use is not None:
            raise WrongAccountError(
                f"Your workspaces read {conn.email}. Sign in with that {provider.label} "
                "account, or disconnect it from your profile to use another."
            )
    if not tokens.refresh_token and not (same and conn.refresh_token_enc):
        # Without one the worker could read this mailbox for an hour at most.
        raise NoRefreshTokenError(f"{provider.label} did not allow offline access.")
    if conn is None:
        conn = MailConnection(user_id=user_id, provider=provider, account_id=identity.account_id)
        session.add(conn)
    elif not same:
        conn.account_id = identity.account_id  # no workspace reads it yet: switch account
    _store_tokens(conn, identity, tokens)
    await session.flush()
    return conn


async def disconnect(session: AsyncSession, user_id: uuid.UUID, connection_id: uuid.UUID) -> None:
    """Forget a connection and its tokens. Nothing is revoked at Google or Microsoft; the
    user can remove Demux at myaccount.google.com/permissions or
    account.live.com/consent/Manage. The workspaces reading it pause."""
    conn = await get(session, user_id, connection_id)
    await session.execute(
        delete(MailConnection).where(
            MailConnection.id == conn.id, MailConnection.user_id == user_id
        )
    )


# ------------------------------------------------------------------ worker side


@dataclass(frozen=True)
class ConnectionRef:
    """What the worker needs to open a mailbox (no tokens: they are read when used)."""

    id: uuid.UUID
    provider: MailProvider


def open_mailbox(ref: ConnectionRef | None, session_factory=None, client=None) -> Mailbox:
    """The mailbox a connection reads; None is the dev sample mailbox. `client`: a shared
    httpx client (the mail watch's), left open when the mailbox closes."""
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

        return OutlookMailbox(tokens, client=client)
    from app.mail.gmail import GmailMailbox

    return GmailMailbox(tokens, client=client)
