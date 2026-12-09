"""Mailbox interface shared by Gmail, the fake mailbox and the time-boxed wrapper.

`Mailbox` is the only thing the agent knows about mail: search for threads and read a
thread. Implementations: `gmail.GmailMailbox` (real), `fake.FakeMailbox` (tests, CLI,
eval scenarios), `fake.TimeBoxedMailbox` (replay).
"""

import re
from datetime import datetime
from typing import Protocol

from pydantic import BaseModel


class ThreadSummary(BaseModel):
    thread_id: str
    subject: str
    senders: list[str]
    last_date: datetime
    message_count: int
    snippet: str


class Message(BaseModel):
    message_id: str
    sender: str
    to: list[str] = []
    date: datetime
    subject: str
    body: str
    attachments: list[str] = []


class Thread(BaseModel):
    thread_id: str
    messages: list[Message]


class Mailbox(Protocol):
    async def search(
        self,
        query: str,
        max_results: int = 25,
        after: datetime | None = None,
        before: datetime | None = None,
    ) -> list[ThreadSummary]: ...

    async def get_thread(self, thread_id: str) -> Thread: ...


class WatchableMailbox(Protocol):
    """A mailbox the new-mail watch can ask "anything new?" (app/services/mail_watch.py)."""

    async def new_mail(self, cursor: str | None) -> tuple[bool, str]:
        """Whether mail arrived since `cursor`, and the cursor to pass next time. None
        starts from now (never new mail). One small request; no email is read."""
        ...


class MailboxError(Exception):
    """A mailbox call failed for a reason the agent cannot fix.

    Its message is stored on a failed run and shown in /admin (`mail_error`): fixed
    wording, the endpoint's resource name, HTTP statuses and provider reason codes only
    (`failure`). Never ids, queries or anything read from the mailbox."""


# A provider's error reason as a bare token (Google's `invalidArgument`, Graph's
# `ErrorInvalidRequest`); anything else, such as a message that might quote a query, is
# dropped.
_REASON = re.compile(r"[A-Za-z][A-Za-z0-9_.]{0,63}")


def failure(status: int, reason: object = None) -> str:
    """`HTTP 429 rateLimitExceeded`: a failed response, safe to store and show."""
    if isinstance(reason, str) and _REASON.fullmatch(reason):
        return f"HTTP {status} {reason}"
    return f"HTTP {status}"


class NotFound(MailboxError):
    """The provider answered 404 (a thread, a message, or an expired history id)."""


class ReconnectRequired(MailboxError):
    """The user's Google token is invalid or revoked; they must sign in again."""
