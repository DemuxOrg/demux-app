"""Mail connections: the Gmail, Outlook or IMAP mailbox each workspace reads.

A user connects a mailbox on the create page *before* the workspace exists: the OAuth
callback (or the IMAP form) saves it as their next connection (`workspace_id` NULL, one
per user; a new one replaces it). Creating a workspace attaches it, so every workspace
has its own connection and its own credentials, isolated from the user's other one.

- `save_next`: the OAuth callback for a new workspace.
- `reconnect`: the OAuth callback for an existing workspace. It must be the account the
  workspace already reads (same provider and account id), so a workspace never quietly
  switches to another mailbox; a workspace without a connection may take any.
- `connect_imap`: the IMAP form, for the next workspace or to reconnect one (same
  rule: same server and username). It signs in first, so a wrong password or server is
  reported at once and never saved. `imap_settings` suggests the server for an address
  (app/mail/imap_presets.py, plus a TLS probe of `imap.` / `mail.<domain>`). Both are
  rate limited per user (in this process): the form must not become a way to try
  passwords against mail servers.
- `disconnect`: forgets the tokens (or password). A waiting connection is deleted; a
  workspace's keeps its provider and address (shown, and required on reconnect);
  syncing pauses.
- `open_mailbox`: the Mailbox the worker reads for a connection.

HARD RULE: every query filters by `user_id`; another user's connection is 404.
"""

import asyncio
import re
import ssl
import time
import uuid
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.crypto import encrypt
from app.auth.oauth import Identity, TokenSet
from app.core.config import settings
from app.core.errors import AppError, NotFoundError, ValidationError
from app.mail import imap, imap_presets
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


class ImapConnectFailed(AppError):
    """The IMAP sign-in failed: `imap_auth_failed`, `imap_unreachable`, `imap_tls_failed`,
    `imap_blocked_host` or `imap_starttls_unsupported`."""

    status_code = 400

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.code = f"imap_{reason}"


class TooManyAttemptsError(AppError):
    status_code = 429
    code = "too_many_attempts"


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
    if settings.IMAP_ENABLED:
        out.append(MailProvider.IMAP)
    return out


def require_usable(conn: MailConnection | None, action: str) -> None:
    """Raise unless the worker can read this connection (or the dev sample mailbox).
    `action` ends the message ("before creating a workspace", "first")."""
    if conn is None:
        if sample_mailbox():
            return
        raise MailNotConnectedError(f"Connect an inbox {action}.")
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


# ------------------------------------------------------------------ IMAP

Security = Literal["ssl", "starttls"]
IMAP_PORTS = {993, 143}
ATTEMPTS = 10  # IMAP sign-ins (and, separately, settings lookups) per user per window
ATTEMPT_WINDOW_S = 15 * 60
_HOST = re.compile(r"^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9]$")
_attempts: dict[tuple[str, uuid.UUID], deque[float]] = defaultdict(deque)


@dataclass(frozen=True)
class ImapServer:
    host: str
    port: int
    security: Security
    username: str


@dataclass(frozen=True)
class ImapSettings:
    """Suggested settings for an address, and what the provider wants as a password."""

    server: ImapServer | None  # None: the provider has no IMAP Demux can use
    provider_name: str | None  # "Yahoo Mail"; None for an unknown domain
    login: imap_presets.Login
    note: str | None
    help_url: str | None
    oauth: MailProvider | None  # a configured provider button that reads this inbox
    verified: bool  # the server answered TLS on its port (or is a known preset)


def _rate_limit(kind: str, user_id: uuid.UUID) -> None:
    now = time.monotonic()
    recent = _attempts[(kind, user_id)]
    while recent and recent[0] < now - ATTEMPT_WINDOW_S:
        recent.popleft()
    if len(recent) >= ATTEMPTS:
        raise TooManyAttemptsError("Too many attempts. Wait a few minutes and try again.")
    recent.append(now)


def _ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    if settings.IMAP_CA_FILE and settings.imap_allow_private:
        ctx.load_verify_locations(cafile=settings.IMAP_CA_FILE)
    return ctx


def normalize_host(host: str) -> str:
    """A hostname the form may send (`IMAP.Example.com.`), IDN-encoded, or 422."""
    value = host.strip().lower().rstrip(".")
    try:
        value = value.encode("idna").decode("ascii")
    except UnicodeError as e:
        raise ValidationError("Enter the mail server's name, like imap.example.com.") from e
    if not _HOST.match(value) and not (settings.imap_allow_private and value):
        raise ValidationError("Enter the mail server's name, like imap.example.com.")
    return value


def imap_server(host: str, port: int, security: Security, username: str) -> ImapServer:
    if port not in IMAP_PORTS and not settings.imap_allow_private:
        raise ValidationError("Demux connects on port 993 (SSL/TLS) or 143 (STARTTLS).")
    return ImapServer(normalize_host(host), port, security, username.strip())


def imap_account_id(server: ImapServer) -> str:
    return f"imap:{server.username.lower()}@{server.host}"


async def imap_settings(user_id: uuid.UUID, email: str) -> ImapSettings:
    """What the IMAP form should start with for this address."""
    _rate_limit("settings", user_id)
    preset = imap_presets.preset_for(email)
    oauth = preset.oauth if preset and preset.oauth in configured_providers() else None
    if preset is not None:
        server = (
            ImapServer(preset.host, preset.port, preset.security, email)
            if preset.host and preset.login != "unsupported"
            else None
        )
        return ImapSettings(
            server, preset.name, preset.login, preset.note, preset.help_url, oauth, True
        )
    domain = imap_presets.domain_of(email)
    candidates = [f"imap.{domain}", f"mail.{domain}"]
    ctx = _ssl_context()
    answers = await asyncio.gather(
        *(
            asyncio.to_thread(
                imap.probe_tls, host, allow_private=settings.imap_allow_private, ssl_context=ctx
            )
            for host in candidates
        )
    )
    found = next((h for h, ok in zip(candidates, answers, strict=True) if ok), None)
    server = ImapServer(found or candidates[0], 993, "ssl", email)
    return ImapSettings(server, None, "password", None, None, None, found is not None)


def _store_imap(conn: MailConnection, email: str, server: ImapServer, password: str) -> None:
    conn.email = email
    conn.imap_host = server.host
    conn.imap_port = server.port
    conn.imap_security = server.security
    conn.imap_username = server.username
    conn.password_enc = encrypt(password)
    conn.access_token_enc = None
    conn.token_expires_at = None
    conn.needs_reconnect = False


async def connect_imap(
    session: AsyncSession,
    user_id: uuid.UUID,
    email: str,
    password: str,
    server: ImapServer,
    workspace_id: uuid.UUID | None = None,
) -> MailConnection:
    """Sign in to the server, then save it as the next workspace's mailbox, or as
    `workspace_id`'s (which must already read this account, if it reads one)."""
    account_id = imap_account_id(server)
    conn: MailConnection | None = None
    if workspace_id is not None:
        workspace = await session.scalar(
            select(Workspace.id).where(Workspace.id == workspace_id, Workspace.user_id == user_id)
        )
        if workspace is None:
            raise NotFoundError("Workspace not found.")
        conn = await for_workspace(session, user_id, workspace_id)
        if conn is not None and (conn.provider, conn.account_id) != (
            MailProvider.IMAP,
            account_id,
        ):
            raise WrongAccountError(
                f"This workspace reads {conn.email}. Sign in to that account to reconnect it."
            )
    _rate_limit("connect", user_id)
    login = imap.ImapLogin(
        server.host, server.port, server.security, server.username, password, email
    )
    try:
        await asyncio.to_thread(
            imap.check_login,
            login,
            allow_private=settings.imap_allow_private,
            ssl_context=_ssl_context(),
        )
    except imap.ImapConnectError as e:
        raise ImapConnectFailed(e.code, _failure_message(e, email)) from e
    if workspace_id is not None:
        if conn is None:
            conn = MailConnection(
                user_id=user_id,
                workspace_id=workspace_id,
                provider=MailProvider.IMAP,
                account_id=account_id,
            )
            session.add(conn)
    else:
        await _lock_user(session, user_id)
        current = await next_connection(session, user_id)
        if current is not None and (current.provider, current.account_id) == (
            MailProvider.IMAP,
            account_id,
        ):
            conn = current  # same account again: keep its row
        else:
            if current is not None:
                await session.delete(current)
                await session.flush()
            conn = MailConnection(
                user_id=user_id, provider=MailProvider.IMAP, account_id=account_id
            )
            session.add(conn)
    _store_imap(conn, email, server, password)
    await session.flush()
    return conn


def _failure_message(e: imap.ImapConnectError, email: str) -> str:
    if e.code != "auth_failed":
        return str(e)
    preset = imap_presets.preset_for(email)
    if preset and preset.login == "app_password":
        return (
            f"{preset.name} rejected the password. It needs an app password, "
            "not your account password."
        )
    if preset and preset.login == "oauth":
        return f"{preset.name} doesn't accept passwords over IMAP. Connect it with its button."
    return "The server rejected the email or password. Some providers need an app password."


async def attach(session: AsyncSession, conn: MailConnection, workspace_id: uuid.UUID) -> None:
    conn.workspace_id = workspace_id
    await session.flush()


async def disconnect(session: AsyncSession, user_id: uuid.UUID, connection_id: uuid.UUID) -> None:
    """Forget a connection's tokens (or IMAP password). Nothing is revoked at Google or
    Microsoft: another workspace may read the same account with its own tokens. The
    user can remove Demux at myaccount.google.com/permissions or
    account.live.com/consent/Manage (or delete the app password they gave it)."""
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
    if ref.provider is MailProvider.IMAP:
        from app.auth.tokens import ConnectionImapLogin
        from app.mail.imap import ImapMailbox

        return ImapMailbox(
            ConnectionImapLogin(session_factory, ref.id),
            allow_private=settings.imap_allow_private,
            ssl_context=_ssl_context(),
        )
    tokens = ConnectionTokenProvider(session_factory, ref.id)
    if ref.provider is MailProvider.OUTLOOK:
        from app.mail.outlook import OutlookMailbox

        return OutlookMailbox(tokens)
    from app.mail.gmail import GmailMailbox

    return GmailMailbox(tokens)
