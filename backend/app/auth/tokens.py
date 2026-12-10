"""A valid access token for one mail connection, refreshed and persisted when it expires.

`ConnectionTokenProvider` is what GmailMailbox and OutlookMailbox ask for a token. It
reads the connection with its own short DB sessions (the worker holds no long-lived
session), refreshes through the connection's provider (google.py or microsoft.py), and
stores the new tokens; Microsoft returns a new refresh token every time, which replaces
the old one. A rejected refresh marks the connection `needs_reconnect`.

Workspaces reading the same inbox share its connection, so a refresh locks the row and
first checks whether another run already refreshed it.

`keep_alive` (the worker, hourly) refreshes every usable connection not
refreshed for `KEEP_ALIVE_AFTER`. A refresh token in use never lapses for inactivity
(Microsoft: 90 days, Google: 6 months), Microsoft's rotated one is renewed, and a grant
that died meanwhile (revoked, or Google's 7-day limit for apps in *Testing*) is marked
`needs_reconnect` at once: the user sees "Reconnect" before they try a build, not after.
"""

import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.auth import google, microsoft
from app.auth.crypto import decrypt, encrypt
from app.auth.oauth import TokenSet
from app.mail.base import MailboxError, ReconnectRequired
from app.models.connection import MailConnection, MailProvider

logger = logging.getLogger(__name__)

# An access token lasts an hour (stored as 59 minutes), so one expiring before this was
# last refreshed about a day ago.
KEEP_ALIVE_AFTER = timedelta(hours=24)


async def refresh(provider: MailProvider, refresh_token: str) -> TokenSet:
    # Looked up on each call, so tests can replace a provider's refresh function.
    module = google if provider is MailProvider.GMAIL else microsoft
    return await module.refresh_access_token(refresh_token)


class ConnectionTokenProvider:
    def __init__(self, session_factory, connection_id: uuid.UUID):
        self._session_factory = session_factory
        self._connection_id = connection_id
        self._cached: tuple[str, datetime] | None = None

    async def get(self, force_refresh: bool = False, min_valid: timedelta = timedelta(0)) -> str:
        """A valid access token. `min_valid`: refresh unless the stored one stays valid
        that long (a refresh also proves the grant is still alive)."""
        now = datetime.now(UTC) + min_valid
        if self._cached and not force_refresh and self._cached[1] > now:
            return self._cached[0]
        # After a 401, the token we had is stale; one another run stored since is not.
        stale = self._cached[0] if force_refresh and self._cached else None
        async with self._session_factory() as session:
            conn = await session.get(MailConnection, self._connection_id)
            token = self._stored(conn, now, force_refresh, stale)
            if token:
                return token
            conn = await session.get(
                MailConnection, self._connection_id, with_for_update=True, populate_existing=True
            )
            token = self._stored(conn, now, force_refresh, stale)
            if token:
                return token
            assert conn is not None
            if not conn.refresh_token_enc:
                raise ReconnectRequired("no refresh token")
            try:
                tokens = await refresh(conn.provider, decrypt(conn.refresh_token_enc))
            except ReconnectRequired:
                conn.needs_reconnect = True
                await session.commit()
                raise
            conn.access_token_enc = encrypt(tokens.access_token)
            if tokens.refresh_token:
                conn.refresh_token_enc = encrypt(tokens.refresh_token)
            conn.token_expires_at = tokens.expires_at
            await session.commit()
            self._cached = (tokens.access_token, tokens.expires_at)
            return tokens.access_token

    def _stored(
        self, conn: MailConnection | None, now: datetime, force_refresh: bool, stale: str | None
    ) -> str | None:
        """The stored access token if it can be used, else None (refresh)."""
        if conn is None or conn.needs_reconnect:
            raise ReconnectRequired("reconnect required")
        if not conn.access_token_enc or not conn.token_expires_at or conn.token_expires_at <= now:
            return None
        token = decrypt(conn.access_token_enc)
        if force_refresh and (stale is None or token == stale):
            return None
        self._cached = (token, conn.token_expires_at)
        return token


async def keep_alive(session_factory, now: datetime | None = None) -> tuple[int, int]:
    """Refresh the usable connections idle for `KEEP_ALIVE_AFTER`. Returns (refreshed,
    now needing a reconnect). A failure that isn't the user's (network, provider down)
    is retried next time."""
    now = now or datetime.now(UTC)
    async with session_factory() as session:
        ids = list(
            await session.scalars(
                select(MailConnection.id).where(
                    MailConnection.refresh_token_enc.is_not(None),
                    MailConnection.needs_reconnect.is_(False),
                    (MailConnection.token_expires_at.is_(None))
                    | (MailConnection.token_expires_at < now - KEEP_ALIVE_AFTER),
                )
            )
        )
    refreshed = expired = 0
    for conn_id in ids:
        try:
            await ConnectionTokenProvider(session_factory, conn_id).get(force_refresh=True)
            refreshed += 1
        except ReconnectRequired:
            expired += 1
            logger.info("mail connection needs reconnecting connection=%s", conn_id)
        except MailboxError as e:
            logger.info("keep-alive refresh failed connection=%s (%s)", conn_id, type(e).__name__)
    return refreshed, expired
