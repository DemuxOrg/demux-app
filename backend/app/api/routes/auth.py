"""Mail connections (backend-owned Google and Microsoft OAuth) and `/me`.

Login itself (email + password, emailed code) is better-auth in the Next.js app. Here a
signed-in user connects their inboxes to their account, Gmail and/or Outlook (one of
each), which their workspaces then read:

- `GET /auth/{google|microsoft}/login?next=new|profile`: connect (or reconnect) that
  provider. While a workspace reads it, it must be the same account again (a workspace
  never quietly switches mailbox); to switch, the user disconnects it first.
- `...&next=workspace&workspace=<id>`: the same, back to that workspace's page.

The browser goes to the provider and back to `/auth/{provider}/callback`, which stores
the tokens encrypted on the connection and redirects to the frontend page the flow
started from (`?next=`, from a fixed list) with `?mail=connected&provider=…` or
`?error=<code>&provider=…`. The frontend never sees a mail token.

`/me` reads the signed-in user, including their inboxes and their access
(subscription, trial, free access, or none); `PATCH /me` edits their first and last
name; `DELETE /me/mailboxes/{id}` disconnects one inbox (open without a subscription:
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

from app.api.deps import CurrentUser, SessionDep, StripeDep, get_current_user, is_admin
from app.api.routes.billing import StripeUnavailableError
from app.auth import google, microsoft
from app.auth.oauth import OAuthError
from app.auth.session import (
    STATE_COOKIE,
    STATE_MAX_AGE_S,
    check_state,
    cookie_secure,
    make_state,
)
from app.billing.stripe_api import StripeError
from app.core.config import settings
from app.core.errors import AppError, NotFoundError, UnauthorizedError
from app.models.connection import MailProvider
from app.models.user import User
from app.models.workspace import Workspace
from app.schemas.workspace import AccessInfo, Me, MeUpdate, NewWorkspaces, mailbox_read
from app.services import access, billing, connections, users, workspaces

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
    workspace_id = _workspace_id(workspace)
    if workspace_id is not None and (
        await session.scalar(
            select(Workspace.id).where(Workspace.id == workspace_id, Workspace.user_id == user.id)
        )
        is None
    ):
        raise NotFoundError("Workspace not found.")  # only back to the user's own
    # Reconnecting: suggest the account already connected.
    conn = await connections.for_provider(session, user.id, provider)
    login_hint = conn.email if conn else None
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
        return _cleared(_frontend(back, error=code, provider=provider.value))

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
        await connections.save(session, user.id, provider, identity, tokens)
    except connections.WrongAccountError:
        return fail("wrong_account")
    except connections.NoRefreshTokenError:
        return fail("no_offline_access")
    logger.info("mailbox connected: user=%s provider=%s", user.id, provider.value)
    return _cleared(_frontend(back, mail="connected", provider=provider.value))


def _cleared(resp: RedirectResponse) -> RedirectResponse:
    """The flow's one-time cookies are dropped however the callback ends, so a state
    can't be presented a second time."""
    for name in (STATE_COOKIE, NEXT_COOKIE, WORKSPACE_COOKIE):
        resp.delete_cookie(name, path=COOKIE_PATH)
    return resp


async def _me(session: AsyncSession, user: User) -> Me:
    a = await access.for_user(session, user)
    conns = await connections.list_for_user(session, user.id)
    names = await connections.workspace_names(session, user.id)
    allowance = await workspaces.monthly_allowance(session, user.id)
    return Me(
        email=user.email,
        name=user.name,
        first_name=user.first_name,
        last_name=user.last_name,
        mailboxes=[mailbox_read(c, names.get(c.provider)) for c in conns],
        mail_providers=[p.value for p in connections.configured_providers()],
        sample_mailbox=connections.sample_mailbox(),
        is_admin=is_admin(user),
        new_workspaces=NewWorkspaces(
            limit=allowance.limit,
            used=allowance.used,
            remaining=allowance.remaining,
            resets_at=allowance.resets_at,
        ),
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


@router.delete("/me/mailboxes/{mailbox_id}", response_model=Me)
async def disconnect_mailbox(mailbox_id: uuid.UUID, user: CurrentUser, session: SessionDep) -> Me:
    """Disconnect one inbox. The workspaces reading it stay; they pause until it is
    connected again."""
    await connections.disconnect(session, user.id, mailbox_id)
    logger.info("mailbox disconnected: user=%s mailbox=%s", user.id, mailbox_id)
    return await _me(session, user)


@router.post("/me/access/refresh", response_model=Me)
async def refresh_access(user: CurrentUser, session: SessionDep, stripe: StripeDep) -> Me:
    """Re-read this user's Stripe customers now (after subscribing on the landing page).
    Stripe unreachable: 502 `stripe_unavailable` (the page asks to try again)."""
    if stripe is not None:
        try:
            await billing.sync_email(session, stripe, access.normalize_email(user.email))
        except StripeError as e:
            logger.warning("access refresh could not reach Stripe: %s", e)
            raise StripeUnavailableError(
                "We couldn't check your subscription just now. Try again in a minute."
            ) from e
    return await _me(session, user)
