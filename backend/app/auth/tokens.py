"""A valid access token for one mail connection, refreshed and persisted when it expires.

`ConnectionTokenProvider` is what GmailMailbox and OutlookMailbox ask for a token. It
reads the connection with its own short DB sessions (the worker holds no long-lived
session), refreshes through the connection's provider (google.py or microsoft.py), and
stores the new tokens; Microsoft returns a new refresh token every time, which replaces
the old one. A rejected refresh marks the connection `needs_reconnect`. The tokens are
encrypted with the user's key (`conn.access_token` / `conn.refresh_token` decrypt them).

Workspaces reading the same inbox share its connection, so a refresh locks the row and
first checks whether another run already refreshed it.
"""

import uuid
from datetime import UTC, datetime

from app.auth import google, microsoft
from app.auth.oauth import TokenSet
from app.mail.base import ReconnectRequired
from app.models.connection import MailConnection, MailProvider


async def refresh(provider: MailProvider, refresh_token: str) -> TokenSet:
    # Looked up on each call, so tests can replace a provider's refresh function.
    module = google if provider is MailProvider.GMAIL else microsoft
    return await module.refresh_access_token(refresh_token)


class ConnectionTokenProvider:
    def __init__(self, session_factory, connection_id: uuid.UUID):
        self._session_factory = session_factory
        self._connection_id = connection_id
        self._cached: tuple[str, datetime] | None = None

    async def get(self, force_refresh: bool = False) -> str:
        now = datetime.now(UTC)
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
            if not conn.refresh_token:
                raise ReconnectRequired("no refresh token")
            try:
                tokens = await refresh(conn.provider, conn.refresh_token)
            except ReconnectRequired:
                conn.needs_reconnect = True
                await session.commit()
                raise
            conn.access_token = tokens.access_token
            if tokens.refresh_token:
                conn.refresh_token = tokens.refresh_token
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
        token = conn.access_token
        if force_refresh and (stale is None or token == stale):
            return None
        self._cached = (token, conn.token_expires_at)
        return token
