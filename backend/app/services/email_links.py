"""Where "Open email" goes: a record's source email, in the inbox the workspace reads.

The app's `openEmail(record)` (bridge `demux.openSource`, frontend/theme.md §10.3) opens
`GET /workspaces/{id}/email?thread=…` in a new tab, which redirects to:
- Gmail: the thread in Gmail, signed in as the connected inbox (`authuser`), so it opens
  in the right account when the browser is signed in to several.
- Outlook: the newest message the workspace's records cite in that conversation, in
  Outlook on the web, from Graph's `webLink` (Microsoft's own link, for work, school and
  personal accounts alike).

Only a thread that one of the workspace's records cites can be opened (404 otherwise),
so the route never reaches into the rest of the inbox. Logs ids only.
"""

import logging
from urllib.parse import quote, urlencode

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, NotFoundError
from app.mail.base import MailboxError, ReconnectRequired
from app.models.connection import MailProvider
from app.models.workspace import Workspace
from app.services import connections
from app.services.connections import ConnectionRef

logger = logging.getLogger(__name__)

MAX_THREAD_ID = 512


class InboxUnreadableError(AppError):
    """The inbox isn't connected or needs reconnecting: the workspace page says so."""

    status_code = 409
    code = "reconnect_required"


class MailUnavailableError(AppError):
    status_code = 502
    code = "mail_unavailable"


def cited_messages(data: dict, thread_id: str) -> list[str]:
    """The ids of the messages in `thread_id` that the workspace's records cite, newest
    last (each record lists its sources oldest first)."""
    out: list[str] = []
    for records in (data or {}).values():
        if not isinstance(records, dict):
            continue
        for rec in records.values():
            for s in (rec or {}).get("_sources") or []:
                if isinstance(s, dict) and s.get("thread_id") == thread_id:
                    mid = s.get("message_id")
                    if isinstance(mid, str) and mid and mid not in out:
                        out.append(mid)
    return out


def gmail_url(thread_id: str, address: str | None) -> str:
    thread = quote(thread_id, safe="")
    if not address:
        return f"https://mail.google.com/mail/u/0/#all/{thread}"
    return f"https://mail.google.com/mail/u/?{urlencode({'authuser': address})}#all/{thread}"


async def email_url(
    session: AsyncSession,
    workspace: Workspace,
    thread_id: str,
    mailbox_factory=None,
) -> str:
    """The URL of the email; `workspace` is already the user's own."""
    if not thread_id or len(thread_id) > MAX_THREAD_ID:
        raise NotFoundError("Email not found.")
    messages = cited_messages(workspace.data or {}, thread_id)
    if not messages:
        raise NotFoundError("Email not found.")
    provider = workspace.mail_provider
    if provider is None:
        raise NotFoundError("This workspace reads the sample mailbox: its emails can't be opened.")
    conn = await connections.for_workspace(session, workspace)
    if provider is MailProvider.GMAIL:
        return gmail_url(thread_id, conn.email if conn else None)

    if not connections.usable(conn):
        raise InboxUnreadableError(f"Reconnect {provider.label} to open its emails.")
    assert conn is not None
    mailbox = (mailbox_factory or connections.open_mailbox)(ConnectionRef(conn.id, conn.provider))
    try:
        link = await mailbox.web_link(messages[-1], thread_id)
    except ReconnectRequired as e:
        raise InboxUnreadableError(f"Reconnect {provider.label} to open its emails.") from e
    except MailboxError as e:
        logger.info("open email failed workspace=%s provider=%s", workspace.id, provider.value)
        raise MailUnavailableError(f"{provider.label} didn't answer. Try again.") from e
    finally:
        aclose = getattr(mailbox, "aclose", None)
        if aclose:
            await aclose()
    if not link:
        raise NotFoundError(f"This email is no longer in {provider.label}.")
    return link
