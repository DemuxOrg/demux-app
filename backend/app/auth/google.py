"""Gmail connection: Google OAuth (authorization code flow, backend-owned), token refresh.

This is not login (better-auth handles that). Each workspace reads one mailbox through
its own connection (app/models/connection.py); this module only talks to Google.

Endpoints from Google's OAuth 2.0 for web server apps documentation:
- authorization: https://accounts.google.com/o/oauth2/v2/auth
- token exchange / refresh: https://oauth2.googleapis.com/token
- identity: the userinfo endpoint (`sub` and `email`), which avoids verifying the
  `id_token` JWT ourselves.

`invalid_grant` on refresh (revoked, or the ~7-day expiry for apps in *Testing*) raises
ReconnectRequired, which marks the connection `needs_reconnect`. A rejected *client* (a
wrong GOOGLE_CLIENT_SECRET), a 5xx or a network error raise MailboxError instead: the
user's grant is fine, so nobody is asked to reconnect.
"""

import logging
from urllib.parse import urlencode

import httpx

from app.auth.oauth import Identity, OAuthError, TokenSet, token_set
from app.core.config import settings
from app.mail.base import MailboxError, ReconnectRequired

logger = logging.getLogger(__name__)

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
GMAIL_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
SCOPES = f"openid email {GMAIL_SCOPE}"


def authorization_url(state: str, login_hint: str | None = None) -> str:
    params = {
        "client_id": settings.GOOGLE_CLIENT_ID,
        "redirect_uri": settings.google_redirect_uri,
        "response_type": "code",
        "scope": SCOPES,
        "access_type": "offline",
        # select_account: always show Google's account chooser. With "consent" alone,
        # Google silently reuses the Google account the browser is signed in to.
        # consent: always return a refresh token.
        "prompt": "select_account consent",
        "include_granted_scopes": "true",
        "state": state,
    }
    if login_hint:  # a reconnect: suggest the account the workspace already reads
        params["login_hint"] = login_hint
    return f"{AUTH_URL}?{urlencode(params)}"


def has_mail_scope(scope: str) -> bool:
    return GMAIL_SCOPE in scope.split()


async def exchange_code(code: str) -> tuple[TokenSet, Identity]:
    """Exchange an authorization code for tokens and the Google account they belong to."""
    async with httpx.AsyncClient(timeout=20) as client:
        resp = await client.post(
            TOKEN_URL,
            data={
                "code": code,
                "client_id": settings.GOOGLE_CLIENT_ID,
                "client_secret": settings.GOOGLE_CLIENT_SECRET,
                "redirect_uri": settings.google_redirect_uri,
                "grant_type": "authorization_code",
            },
        )
        if resp.status_code != 200:
            logger.warning("google code exchange failed: status=%s", resp.status_code)
            raise OAuthError("Google sign-in failed.")
        body = resp.json()
        tokens = token_set(body)
        info = await client.get(
            USERINFO_URL, headers={"Authorization": f"Bearer {tokens.access_token}"}
        )
        if info.status_code != 200:
            raise OAuthError("Could not read the Google account.")
        user = info.json()
    return tokens, Identity(
        account_id=user["sub"], email=user["email"], scope=body.get("scope", "")
    )


async def refresh_access_token(refresh_token: str) -> TokenSet:
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            resp = await client.post(
                TOKEN_URL,
                data={
                    "client_id": settings.GOOGLE_CLIENT_ID,
                    "client_secret": settings.GOOGLE_CLIENT_SECRET,
                    "refresh_token": refresh_token,
                    "grant_type": "refresh_token",
                },
            )
    except httpx.TransportError as e:  # a network blip: try again later, no reconnect
        raise MailboxError(f"Google token refresh failed ({type(e).__name__})") from e
    if resp.status_code in (400, 401):
        err = _error(resp)
        if err in ("invalid_client", "unauthorized_client"):
            # Demux's own credentials (GOOGLE_CLIENT_SECRET): the operator's problem, so
            # users are not asked to reconnect and it works again once fixed.
            logger.warning("google rejected the client: %s (GOOGLE_CLIENT_SECRET?)", err)
            raise MailboxError("Google rejected Demux's app credentials")
        if err == "invalid_grant" or resp.status_code == 401:
            raise ReconnectRequired(err or "token refresh rejected")
    if resp.status_code >= 400:
        raise MailboxError(f"Google token refresh failed (HTTP {resp.status_code})")
    return token_set(resp.json())


def _error(resp: httpx.Response) -> str:
    """The OAuth error code only (never the description)."""
    try:
        return str(resp.json().get("error", ""))
    except ValueError:
        return ""
