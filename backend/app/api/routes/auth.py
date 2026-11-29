"""Mail connections (backend-owned Google and Microsoft OAuth) and `/me`.

Login itself (email + password, emailed code) is better-auth in the Next.js app. Here a
signed-in user connects the mailbox a workspace reads, Gmail or Outlook:

- `GET /auth/{google|microsoft}/login?next=new`: for their next workspace (the create
  page). The connection waits for the workspace and is attached when it is created.
- `...?workspace=<id>&next=workspace|profile`: reconnects that workspace's mailbox; it
  must be the same account (a workspace never quietly switches mailbox).

The browser goes to the provider and back to `/auth/{provider}/callback`, which stores
the tokens encrypted on the connection and redirects to the frontend page the flow
started from (`?next=`, from a fixed list) with `?mail=connected&provider=…` or
`?error=<code>&provider=…`. The frontend never sees a mail token.

Any other provider connects over IMAP with a password, without leaving the page:
`POST /me/mailboxes/imap/settings` suggests the server for an address (and says whether
it needs an app password), `POST /me/mailboxes/imap` signs in and saves the inbox for the
next workspace, or reconnects `workspace_id`'s (same server and username only). Both
need access, like the workspaces.

`/me` reads the signed-in user, including their mailboxes and their access
(subscription, trial, free access, or none); `PATCH /me` edits their first and last
name; `DELETE /me/mailboxes/{id}` disconnects one mailbox (open without a subscription:
anyone may cut Demux off their mail); `POST /me/access/refresh` re-reads their
subscription from Stripe (the "Check again" button after subscribing).
"""

import logging
import uuid
from types import ModuleType
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    CurrentUser,
    EntitledUser,
    SessionDep,
    StripeDep,
    get_current_user,
    is_admin,
)
from app.auth import google, microsoft
from app.auth.oauth import OAuthError
from app.auth.session import (
    STATE_COOKIE,
    STATE_MAX_AGE_S,
    check_state,
    cookie_secure,
    make_state,
)
from app.core.config import settings
from app.core.errors import AppError, NotFoundError, UnauthorizedError
from app.models.connection import MailProvider
from app.models.user import User
from app.models.workspace import Workspace
from app.schemas.workspace import (
    AccessInfo,
    ImapConnect,
    ImapLookup,
    ImapServerRead,
    ImapSettingsRead,
    Me,
    MeUpdate,
    mailbox_read,
)
from app.services import access, billing, connections, users

logger = logging.getLogger(__name__)

router = APIRouter(tags=["auth"])

# URL segment → provider and its OAuth module.
PROVIDERS: dict[str, tuple[MailProvider, ModuleType]] = {
    "google": (MailProvider.GMAIL, google),
    "microsoft": (MailProvider.OUTLOOK, microsoft),
}

# Where the frontend sends the user back after the provider, by `?next=` key. A fixed
# list, so the parameter can never redirect anywhere else.
NEXT_PAGES = {"new": "/workspaces/new", "profile": "/profile", "workspace": "/workspaces/{id}"}
NEXT_COOKIE = "demux_oauth_next"
WORKSPACE_COOKIE = "demux_oauth_workspace"
COOKIE_PATH = "/api/v1/auth"


class NotConfiguredError(AppError):
    status_code = 503
    code = "mail_not_configured"


def _frontend(path: str, **params: str) -> RedirectResponse:
    query = f"?{urlencode(params)}" if params else ""
    return RedirectResponse(f"{settings.FRONTEND_URL}{path}{query}", status_code=302)


async def _signed_in(request: Request, session: SessionDep) -> User | None:
    try:
        return await get_current_user(request, session)
    except UnauthorizedError:
        return None


def _provider(name: str) -> tuple[MailProvider, ModuleType]:
    if name not in PROVIDERS:
        raise NotFoundError("Unknown mail provider.")
    return PROVIDERS[name]


def _configured(provider: MailProvider) -> bool:
    if provider is MailProvider.GMAIL:
        return settings.google_configured
    return settings.microsoft_configured


def _workspace_id(raw: str | None) -> uuid.UUID | None:
    try:
        return uuid.UUID(raw) if raw else None
    except ValueError:
        return None


def _back(next_key: str | None, workspace_id: uuid.UUID | None) -> str:
    if next_key == "workspace" and workspace_id:
        return NEXT_PAGES["workspace"].format(id=workspace_id)
    if next_key in ("new", "profile"):
        return NEXT_PAGES[next_key]
    return NEXT_PAGES["profile"] if workspace_id else NEXT_PAGES["new"]


@router.get("/auth/{provider_name}/login")
async def mail_login(
    provider_name: str,
    request: Request,
    session: SessionDep,
    next: str = "new",
    workspace: str | None = None,
) -> RedirectResponse:
    """Start connecting Gmail (`google`) or Outlook (`microsoft`). Needs a signed-in user."""
    provider, module = _provider(provider_name)
    user = await _signed_in(request, session)
    if user is None:
        return _frontend("/login")
    if not _configured(provider):
        raise NotConfiguredError(f"{provider.label} connection is not configured on this server.")
    login_hint = None
    workspace_id = _workspace_id(workspace)
    if workspace_id is not None:
        # Reconnecting: only the user's own workspace, and suggest its account.
        if (
            await session.scalar(
                select(Workspace.id).where(
                    Workspace.id == workspace_id, Workspace.user_id == user.id
                )
            )
            is None
        ):
            raise NotFoundError("Workspace not found.")
        conn = await connections.for_workspace(session, user.id, workspace_id)
        login_hint = conn.email if conn and conn.provider is provider else None
    nonce, state = make_state()
    resp = RedirectResponse(module.authorization_url(state, login_hint), status_code=302)
    cookies = {
        STATE_COOKIE: nonce,
        NEXT_COOKIE: next if next in NEXT_PAGES else "new",
        WORKSPACE_COOKIE: str(workspace_id) if workspace_id else "",
    }
    for name, value in cookies.items():
        resp.set_cookie(
            name,
            value,
            max_age=STATE_MAX_AGE_S,
            httponly=True,
            samesite="lax",
            secure=cookie_secure(),
            path=COOKIE_PATH,
        )
    return resp


@router.get("/auth/{provider_name}/callback")
async def mail_callback(
    provider_name: str,
    request: Request,
    session: SessionDep,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> RedirectResponse:
    provider, module = _provider(provider_name)
    user = await _signed_in(request, session)
    if user is None:
        return _frontend("/login")
    workspace_id = _workspace_id(request.cookies.get(WORKSPACE_COOKIE))
    back = _back(request.cookies.get(NEXT_COOKIE), workspace_id)

    def fail(code: str) -> RedirectResponse:
        return _frontend(back, error=code, provider=provider.value)

    if error or not code or not state:
        return fail("denied")
    if not check_state(state, request.cookies.get(STATE_COOKIE)):
        return fail("bad_state")
    try:
        tokens, identity = await module.exchange_code(code)
    except OAuthError:
        return fail("failed")
    if not module.has_mail_scope(identity.scope):
        return fail("scope_missing")
    try:
        if workspace_id is not None:
            await connections.reconnect(session, user.id, workspace_id, provider, identity, tokens)
        else:
            await connections.save_next(session, user.id, provider, identity, tokens)
    except connections.WrongAccountError:
        return fail("wrong_account")
    except connections.NoRefreshTokenError:
        return fail("no_offline_access")
    except NotFoundError:
        return fail("not_found")
    logger.info(
        "mailbox connected: user=%s provider=%s workspace=%s",
        user.id,
        provider.value,
        workspace_id,
    )
    resp = _frontend(back, mail="connected", provider=provider.value)
    for name in (STATE_COOKIE, NEXT_COOKIE, WORKSPACE_COOKIE):
        resp.delete_cookie(name, path=COOKIE_PATH)
    return resp


async def _me(session: AsyncSession, user: User) -> Me:
    a = await access.for_user(session, user)
    conns = await connections.list_for_user(session, user.id)
    names = dict(
        (
            await session.execute(
                select(Workspace.id, Workspace.name).where(Workspace.user_id == user.id)
            )
        ).all()
    )
    return Me(
        email=user.email,
        name=user.name,
        first_name=user.first_name,
        last_name=user.last_name,
        mailboxes=[mailbox_read(c, names.get(c.workspace_id)) for c in conns],
        mail_providers=[p.value for p in connections.configured_providers()],
        sample_mailbox=connections.sample_mailbox(),
        is_admin=is_admin(user),
        access=AccessInfo(
            status=a.status.value,
            ends_at=a.ends_at,
            subscribe_url=a.subscribe_url,
        ),
    )


@router.get("/me", response_model=Me)
async def me(user: CurrentUser, session: SessionDep) -> Me:
    return await _me(session, user)


@router.patch("/me", response_model=Me)
async def update_me(body: MeUpdate, user: CurrentUser, session: SessionDep) -> Me:
    await users.rename(session, user, body.first_name, body.last_name)
    return await _me(session, user)


def _require_imap() -> None:
    if not settings.IMAP_ENABLED:
        raise NotConfiguredError("IMAP connection is not enabled on this server.")


@router.post("/me/mailboxes/imap/settings", response_model=ImapSettingsRead)
async def imap_settings(body: ImapLookup, user: EntitledUser) -> ImapSettingsRead:
    """Suggested server settings for an address (a preset, or a probed `imap.<domain>`)."""
    _require_imap()
    found = await connections.imap_settings(user.id, body.email)
    server = found.server
    return ImapSettingsRead(
        server=ImapServerRead(
            host=server.host, port=server.port, security=server.security, username=server.username
        )
        if server
        else None,
        provider_name=found.provider_name,
        login=found.login,
        note=found.note,
        help_url=found.help_url,
        oauth=found.oauth.value if found.oauth else None,
        verified=found.verified,
        source=found.source,
    )


@router.post("/me/mailboxes/imap", response_model=Me)
async def connect_imap(body: ImapConnect, user: EntitledUser, session: SessionDep) -> Me:
    """Sign in to an IMAP inbox and save it (next workspace, or reconnect one)."""
    _require_imap()
    server = connections.imap_server(
        body.host, body.port, body.security, body.username or body.email
    )
    try:
        await connections.connect_imap(
            session, user.id, body.email, body.password, server, body.workspace_id
        )
    except connections.ImapConnectFailed as e:
        logger.info("imap connect failed: user=%s code=%s", user.id, e.code)
        raise
    logger.info("mailbox connected: user=%s provider=imap workspace=%s", user.id, body.workspace_id)
    return await _me(session, user)


@router.delete("/me/mailboxes/{mailbox_id}", response_model=Me)
async def disconnect_mailbox(mailbox_id: uuid.UUID, user: CurrentUser, session: SessionDep) -> Me:
    """Disconnect one mailbox. Its workspace stays; syncing pauses until reconnected."""
    await connections.disconnect(session, user.id, mailbox_id)
    logger.info("mailbox disconnected: user=%s mailbox=%s", user.id, mailbox_id)
    return await _me(session, user)


@router.post("/me/access/refresh", response_model=Me)
async def refresh_access(user: CurrentUser, session: SessionDep, stripe: StripeDep) -> Me:
    """Re-read this user's Stripe customers now (after subscribing on the landing page)."""
    if stripe is not None:
        await billing.sync_email(session, stripe, access.normalize_email(user.email))
    return await _me(session, user)
