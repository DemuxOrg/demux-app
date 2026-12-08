"""Login session (owned by better-auth) and the Gmail OAuth state.

Login is handled by better-auth in the Next.js app. It sets an httpOnly cookie named
`demux.session_token` (`__Secure-demux.session_token` over HTTPS) whose value is
`<token>.<signature>` (URL-encoded), the signature being base64 HMAC-SHA-256 of the token
with BETTER_AUTH_SECRET. Frontend and backend share one site (localhost, or subdomains
of one domain with AUTH_COOKIE_DOMAIN set in the frontend), so the browser sends the
cookie to this API too. We look the token up in `auth_sessions`: the token is 32 random
characters, unguessable, and the row is deleted on sign-out. The signature is checked
only to log a BETTER_AUTH_SECRET mismatch (see `verified_token`).

OAuth `state` for the Gmail connection is a signed, short-lived nonce that is also set in
a cookie so the callback can check that the same browser started the flow.
"""

import base64
import hashlib
import hmac
import logging
import secrets
from datetime import UTC, datetime
from urllib.parse import quote, unquote

from itsdangerous import BadSignature, URLSafeTimedSerializer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Env, settings
from app.models.auth import AuthSession
from app.models.user import User

# Must match `advanced.cookiePrefix` in frontend/src/lib/auth.ts.
SESSION_COOKIES = ("__Secure-demux.session_token", "demux.session_token")
STATE_COOKIE = "demux_oauth_state"
STATE_MAX_AGE_S = 600


logger = logging.getLogger(__name__)


def session_cookie(cookies: dict[str, str]) -> str | None:
    """The raw session cookie, if the browser sent one."""
    return next((cookies[name] for name in SESSION_COOKIES if cookies.get(name)), None)


def _signature(token: str, secret: str) -> bytes:
    return hmac.new(secret.encode(), token.encode(), hashlib.sha256).digest()


def sign_session_token(token: str, secret: str | None = None) -> str:
    """The cookie value better-auth would set for `token` (tests, scripts)."""
    sig = base64.b64encode(_signature(token, secret or settings.BETTER_AUTH_SECRET)).decode()
    return quote(f"{token}.{sig}", safe="")


def secret_fingerprint(secret: str | None = None) -> str:
    """8 hex characters naming BETTER_AUTH_SECRET without revealing it.

    The frontend logs the same fingerprint at startup (frontend/src/lib/auth.ts): if the two
    differ, every session cookie fails the signature check and every API call answers 401
    right after a successful sign-in."""
    value = settings.BETTER_AUTH_SECRET if secret is None else secret
    return hashlib.sha256(f"demux-secret-fingerprint/{value}".encode()).hexdigest()[:8]


def verified_token(cookie: str) -> str | None:
    """The session token in a better-auth cookie (`<token>.<signature>`), else None.

    The token is what authenticates: it is looked up in `auth_sessions`, as before
    20261205. The signature is checked only to log a BETTER_AUTH_SECRET mismatch between
    the frontend and this API; a mismatch doesn't refuse the session, because refusing
    it signed every user out in production (frontend and API containers held different
    secrets) with nothing users could do about it."""
    value = unquote(cookie)
    token, dot, sig = value.rpartition(".")
    if not dot or not token:
        return None
    secret = settings.BETTER_AUTH_SECRET
    if secret and not _signature_matches(token, sig, secret):
        logger.warning(
            "session cookie signature does not match BETTER_AUTH_SECRET (API fingerprint "
            "%s; compare with the frontend's startup log). Accepted: the token decides.",
            secret_fingerprint(secret),
        )
    return token


def _signature_matches(token: str, sig: str, secret: str) -> bool:
    try:
        given = base64.b64decode(sig, validate=True)
    except ValueError:
        return False
    return hmac.compare_digest(given, _signature(token, secret))


async def user_for_session_token(session: AsyncSession, token: str) -> User | None:
    """The verified user behind a live better-auth session, or None."""
    return await session.scalar(
        select(User)
        .join(AuthSession, AuthSession.user_id == User.id)
        .where(
            AuthSession.token == token,
            AuthSession.expires_at > datetime.now(UTC),
            User.email_verified.is_(True),
        )
    )


def _serializer(salt: str) -> URLSafeTimedSerializer:
    if not settings.SECRET_KEY:
        raise RuntimeError("SECRET_KEY is not set (run `make setup`).")
    return URLSafeTimedSerializer(settings.SECRET_KEY, salt=salt)


def make_state() -> tuple[str, str]:
    """Return (nonce, signed_state). The nonce goes in a cookie, the state to Google."""
    nonce = secrets.token_urlsafe(24)
    return nonce, _serializer("oauth-state").dumps(nonce)


def check_state(state: str, nonce_cookie: str | None) -> bool:
    if not nonce_cookie:
        return False
    try:
        nonce = _serializer("oauth-state").loads(state, max_age=STATE_MAX_AGE_S)
    except BadSignature:
        return False
    return secrets.compare_digest(str(nonce), nonce_cookie)


def cookie_secure() -> bool:
    return settings.ENV == Env.PROD
