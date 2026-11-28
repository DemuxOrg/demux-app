"""What the Google and Microsoft OAuth modules share: the token set and the error type.

Both providers use the OAuth 2.0 authorization code flow, owned by the backend (the
frontend never sees a mail token). The provider modules are `google.py` and
`microsoft.py`; `tokens.py` keeps a connection's access token fresh.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta


class OAuthError(Exception):
    """The provider refused the sign-in (the user sees a short error, never details)."""


@dataclass
class TokenSet:
    access_token: str
    refresh_token: str | None
    expires_at: datetime


def token_set(body: dict) -> TokenSet:
    """A token endpoint response as a TokenSet; expiry is kept one minute early."""
    return TokenSet(
        access_token=body["access_token"],
        refresh_token=body.get("refresh_token"),
        expires_at=datetime.now(UTC) + timedelta(seconds=int(body.get("expires_in", 3600)) - 60),
    )


@dataclass
class Identity:
    """The mailbox account a code exchange signed in to."""

    account_id: str  # stable: Google `sub`, Microsoft user `id`
    email: str
    scope: str  # granted scopes, space separated
