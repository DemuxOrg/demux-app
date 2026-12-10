"""Outlook connection: Microsoft identity platform OAuth (authorization code flow,
backend-owned), token refresh.

Like `google.py`, this is not login; it connects the Outlook mailbox one workspace
reads. The app registration and its settings are described in docs/OUTLOOK_SETUP.md.

Endpoints (Microsoft identity platform v2.0, tenant `MICROSOFT_TENANT`, default
`common` so personal outlook.com / hotmail.com and work or school accounts both work):
- authorization: https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize
- token exchange / refresh: https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token
- identity: Microsoft Graph `GET /me` (`id`, `mail`, `userPrincipalName`).

Scopes: `Mail.Read` (read-only mail), `User.Read` (the address), `offline_access` (a
refresh token). Microsoft rotates refresh tokens: every refresh returns a new one, which
replaces the stored one. A rejected refresh token (revoked, expired, consent withdrawn)
raises ReconnectRequired. A rejected *client* (an expired MICROSOFT_CLIENT_SECRET) is
the operator's problem, not the user's: it raises MailboxError, so connections are not
marked for reconnecting and work again once the secret is replaced.
"""

import logging
from urllib.parse import unquote, urlencode

import httpx

from app.auth.oauth import Identity, OAuthError, TokenSet, token_set
from app.core.config import settings
from app.mail.base import MailboxError, ReconnectRequired

logger = logging.getLogger(__name__)

GRAPH = "https://graph.microsoft.com/v1.0"
SCOPES = (
    "openid email profile offline_access "
    "https://graph.microsoft.com/User.Read https://graph.microsoft.com/Mail.Read"
)
# Errors meaning the user must sign in again (AADSTS codes come in error_description).
RECONNECT_ERRORS = {"invalid_grant", "interaction_required", "consent_required", "login_required"}


def _login_base() -> str:
    return f"https://login.microsoftonline.com/{settings.MICROSOFT_TENANT}/oauth2/v2.0"


def authorization_url(state: str, login_hint: str | None = None) -> str:
    params = {
        "client_id": settings.MICROSOFT_CLIENT_ID,
        "redirect_uri": settings.microsoft_redirect_uri,
        "response_type": "code",
        "response_mode": "query",
        "scope": SCOPES,
        # Always show the account picker, so a browser signed in to one Microsoft
        # account can still connect another mailbox.
        "prompt": "select_account",
        "state": state,
    }
    if login_hint:
        params["login_hint"] = login_hint
    return f"{_login_base()}/authorize?{urlencode(params)}"


def has_mail_scope(scope: str) -> bool:
    granted = {s.rsplit("/", 1)[-1] for s in unquote(scope).lower().split()}
    return bool(granted & {"mail.read", "mail.readwrite"})


async def exchange_code(code: str) -> tuple[TokenSet, Identity]:
    """Exchange an authorization code for tokens and the Microsoft account they belong to."""
    async with httpx.AsyncClient(timeout=20) as client:
        resp = await client.post(
            f"{_login_base()}/token",
            data={
                "client_id": settings.MICROSOFT_CLIENT_ID,
                "client_secret": settings.MICROSOFT_CLIENT_SECRET,
                "code": code,
                "redirect_uri": settings.microsoft_redirect_uri,
                "grant_type": "authorization_code",
                "scope": SCOPES,
            },
        )
        if resp.status_code != 200:
            logger.warning(
                "microsoft code exchange failed: status=%s error=%s",
                resp.status_code,
                _error(resp),
            )
            raise OAuthError("Microsoft sign-in failed.")
        body = resp.json()
        tokens = token_set(body)
        info = await client.get(
            f"{GRAPH}/me",
            params={"$select": "id,mail,userPrincipalName"},
            headers={"Authorization": f"Bearer {tokens.access_token}"},
        )
        if info.status_code != 200:
            logger.warning("microsoft /me failed: status=%s", info.status_code)
            raise OAuthError("Could not read the Microsoft account.")
        me = info.json()
    email = me.get("mail") or me.get("userPrincipalName") or ""
    if not me.get("id") or not email:
        raise OAuthError("Could not read the Microsoft account.")
    return tokens, Identity(account_id=me["id"], email=email, scope=body.get("scope", ""))


def _error(resp: httpx.Response) -> str:
    """The OAuth error code only (never the description, which can echo user input)."""
    try:
        return str(resp.json().get("error", ""))
    except ValueError:
        return ""


async def refresh_access_token(refresh_token: str) -> TokenSet:
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            resp = await client.post(
                f"{_login_base()}/token",
                data={
                    "client_id": settings.MICROSOFT_CLIENT_ID,
                    "client_secret": settings.MICROSOFT_CLIENT_SECRET,
                    "refresh_token": refresh_token,
                    "grant_type": "refresh_token",
                    "scope": SCOPES,
                },
            )
    except httpx.TransportError as e:  # a network blip: try again later, no reconnect
        raise MailboxError(f"Microsoft token refresh failed ({type(e).__name__})") from e
    if resp.status_code in (400, 401):
        err = _error(resp)
        if err in ("invalid_client", "unauthorized_client"):
            logger.warning("microsoft rejected the client: %s (MICROSOFT_CLIENT_SECRET?)", err)
            raise MailboxError("Microsoft rejected Demux's app credentials")
        if err in RECONNECT_ERRORS or resp.status_code == 401:
            raise ReconnectRequired(err or "token refresh rejected")
    if resp.status_code >= 400:
        raise MailboxError(f"Microsoft token refresh failed (HTTP {resp.status_code})")
    return token_set(resp.json())
