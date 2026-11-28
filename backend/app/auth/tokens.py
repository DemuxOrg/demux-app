"""A valid access token for one mail connection, refreshed and persisted when it expires.

`ConnectionTokenProvider` is what GmailMailbox and OutlookMailbox ask for a token. It
reads the connection with its own short DB sessions (the worker holds no long-lived
session), refreshes through the connection's provider (google.py or microsoft.py), and
stores the new tokens; Microsoft returns a new refresh token every time, which replaces
the old one. A rejected refresh marks the connection `needs_reconnect`.
"""

import uuid
from datetime import UTC, datetime

from app.auth import google, microsoft
from app.auth.crypto import decrypt, encrypt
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
        async with self._session_factory() as session:
            conn = await session.get(MailConnection, self._connection_id)
            if conn is None or conn.needs_reconnect:
                raise ReconnectRequired("reconnect required")
            if (
                not force_refresh
                and conn.access_token_enc
                and conn.token_expires_at
                and conn.token_expires_at > now
            ):
                token = decrypt(conn.access_token_enc)
                self._cached = (token, conn.token_expires_at)
                return token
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
