"""Outlook mailbox (read-only) over Microsoft Graph v1.0 with httpx.

Same interface as GmailMailbox (app/mail/base.py), so the agent cannot tell them apart.
A Gmail thread is an Outlook *conversation* (`conversationId`).

- `search`, `search_ids`: the agent's Gmail-style query is translated to KQL
  (app/mail/kql.py) for `GET /me/messages?$search=...`. Graph returns up to 1,000
  messages sorted by sent date, newest first, and `$search` cannot be combined with
  `$filter`, so the date window is applied here: messages outside it are skipped, and
  paging stops at the first page entirely older than the window. Matching messages are
  grouped into conversation ids, newest first. A query that translates to nothing
  lists recent mail with `$filter` on `receivedDateTime` instead.
- `get_thread`: the conversation's messages (`$filter=conversationId eq '...'`) with
  plain-text bodies (`Prefer: outlook.body-content-type="text"`, HTML stripped as a
  fallback); attachment names only.
- `count_received`: message ids per day (admin usage stats); no message is read.
- `web_link`: Outlook on the web's own link to a message (Graph `webLink`), for "Open
  email" (app/services/email_links.py); nothing else of the message is read.
- `new_mail`: the new-mail watch (app/services/mail_watch.py): the newest messages by
  `receivedDateTime` since a cursor (ids, dates, folder ids only). The cursor keeps the
  ids already seen at its second, so the same message never counts twice.

Like Gmail's default search, drafts and the Junk Email and Deleted Items folders are
left out. Message ids are immutable ids (`Prefer: IdType="ImmutableId"`), so moving a
message to another folder never makes it look new.

Graph allows four concurrent requests per mailbox per app: the semaphore keeps to that,
and 429/503 are retried after `Retry-After`. On a 401 the token is refreshed once.
Never logs content: endpoints, status codes and Graph error codes only.
"""

import asyncio
import logging
import time
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from urllib.parse import quote

import httpx

from app.mail.base import (
    MailboxError,
    Message,
    NotFound,
    ReconnectRequired,
    Thread,
    ThreadSummary,
    failure,
)
from app.mail.clean import html_to_text
from app.mail.kql import search_param, to_kql

logger = logging.getLogger(__name__)

API = "https://graph.microsoft.com/v1.0/me"
PREFER = 'IdType="ImmutableId", outlook.body-content-type="text"'
SLOW_MS = 5000
PAGE = 100
MAX_RETRY_AFTER_S = 30
# Sent date can precede the received date; a page is "older than the window" only when
# every message on it was sent more than this before the window starts.
SENT_SLACK = timedelta(days=1)
HIDDEN_FOLDERS = ("junkemail", "deleteditems", "drafts")
WATCH_PAGE = 25  # messages per new-mail check; more than this is new mail anyway
NOT_RECEIVED_FOLDERS = (*HIDDEN_FOLDERS, "sentitems")


class TokenProvider(Protocol):
    async def get(self, force_refresh: bool = False) -> str: ...


def _dt(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def _odata_time(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _address(recipient: dict[str, Any] | None) -> str:
    email = (recipient or {}).get("emailAddress") or {}
    name, addr = email.get("name") or "", email.get("address") or ""
    if name and addr and name != addr:
        return f"{name} <{addr}>"
    return addr or name


# 403 codes meaning the token lacks access (consent withdrawn, Mail.Read missing): the
# user reconnects. Other 403s are reported as mailbox errors.
ACCESS_DENIED = {"ErrorAccessDenied", "AccessDenied", "Authorization_RequestDenied"}


def _graph_code(resp: httpx.Response) -> str:
    try:
        return str(resp.json().get("error", {}).get("code", ""))
    except (ValueError, AttributeError):
        return ""


class OutlookMailbox:
    def __init__(
        self,
        tokens: TokenProvider,
        *,
        concurrency: int = 4,
        transport: httpx.AsyncBaseTransport | None = None,
        client: httpx.AsyncClient | None = None,
    ):
        """`client`: a shared HTTP client (the mail watch keeps one for every inbox); it
        stays open when this mailbox is closed."""
        self._tokens = tokens
        self._sem = asyncio.Semaphore(concurrency)
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=30, transport=transport)
        self._folders: dict[str, str] | None = None
        self._folders_lock = asyncio.Lock()

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    # ------------------------------------------------------------------ HTTP

    async def _get(self, url: str, params: dict[str, Any] | None = None) -> Any:
        """GET a Graph path under /me (or an absolute @odata.nextLink)."""
        if not url.startswith("https://"):
            url = f"{API}{url}"
        async with self._sem:
            started = time.monotonic()
            try:
                return await self._request(url, params)
            finally:
                ms = int((time.monotonic() - started) * 1000)
                if ms > SLOW_MS:
                    logger.info("slow outlook request %s ms=%s", _endpoint(url), ms)

    async def _request(self, url: str, params: dict[str, Any] | None) -> Any:
        refresh = False
        endpoint = _endpoint(url)
        last = "no answer"
        for attempt in range(4):
            token = await self._tokens.get(force_refresh=refresh)
            try:
                resp = await self._client.get(
                    url,
                    params=params,
                    headers={"Authorization": f"Bearer {token}", "Prefer": PREFER},
                )
            except httpx.TransportError as e:
                if attempt == 3:
                    raise MailboxError(
                        f"Outlook is unreachable ({endpoint}, {type(e).__name__})"
                    ) from e
                await asyncio.sleep(1 + attempt)
                continue
            if resp.status_code == 401:
                if refresh:
                    raise ReconnectRequired("outlook rejected the token")
                refresh = True
                continue
            if resp.status_code in (429, 500, 502, 503, 504):
                last = failure(resp.status_code, _graph_code(resp))
                await asyncio.sleep(_retry_after(resp, attempt))
                continue
            if resp.status_code == 403:
                code = _graph_code(resp)
                if code and code not in ACCESS_DENIED:
                    # Not about the user's grant (a mailbox policy, a quota): reconnecting
                    # would not help.
                    raise MailboxError(
                        f"Outlook refused the request ({endpoint}, {failure(403, code)})"
                    )
                raise ReconnectRequired("outlook access denied (Mail.Read missing?)")
            if resp.status_code == 404:
                raise NotFound("not found")
            if resp.status_code >= 400:
                # e.g. a search Graph cannot parse: the caller reports it to the agent
                # instead of failing the whole run.
                reason = failure(resp.status_code, _graph_code(resp))
                logger.info("outlook request rejected %s (%s)", endpoint, reason)
                raise MailboxError(f"Outlook rejected the request ({endpoint}, {reason})")
            return resp.json()
        raise MailboxError(f"Outlook kept failing ({endpoint}, {last})")

    async def _folder_ids(self) -> dict[str, str]:
        """Well-known folder name → id, read once per mailbox (missing ones are skipped)."""
        async with self._folders_lock:
            if self._folders is None:

                async def one(name: str) -> tuple[str, str | None]:
                    try:
                        body = await self._get(f"/mailFolders/{name}", {"$select": "id"})
                        return name, body.get("id")
                    except MailboxError:
                        return name, None

                found = await asyncio.gather(*(one(n) for n in NOT_RECEIVED_FOLDERS))
                self._folders = {name: fid for name, fid in found if fid}
        return self._folders

    async def _hidden(self, names: tuple[str, ...] = HIDDEN_FOLDERS) -> set[str]:
        folders = await self._folder_ids()
        return {folders[n] for n in names if n in folders}

    # ------------------------------------------------------------------ search

    async def search(
        self,
        query: str,
        max_results: int = 25,
        after: datetime | None = None,
        before: datetime | None = None,
    ) -> list[ThreadSummary]:
        ids = await self.search_ids(query, max_results, after, before)
        summaries = await asyncio.gather(*(self._summary(c) for c in ids))
        return [s for s in summaries if s is not None]

    async def search_ids(
        self,
        query: str,
        max_results: int = 25,
        after: datetime | None = None,
        before: datetime | None = None,
    ) -> list[str]:
        """Conversation ids (newest first), without fetching the conversations."""
        return await self._search(to_kql(query), max_results, after, before)

    async def search_ids_any(
        self,
        queries: list[str],
        max_results: int = 25,
        after: datetime | None = None,
    ) -> list[str]:
        """Conversations matching any of `queries`, newest first, in one search."""
        kqls = [to_kql(q) for q in queries if q.strip()]
        if not kqls or any(not k for k in kqls):  # one query matches everything
            return await self._search("", max_results, after, None)
        combined = " OR ".join(f"({k})" for k in kqls)
        return await self._search(combined, max_results, after, None)

    async def _search(
        self, kql: str, max_results: int, after: datetime | None, before: datetime | None
    ) -> list[str]:
        hidden = await self._hidden()
        select = "conversationId,receivedDateTime,sentDateTime,parentFolderId,isDraft"
        if kql:
            params: dict[str, Any] | None = {
                "$search": search_param(kql),
                "$select": select,
                "$top": PAGE,
            }
        else:
            window = [f"receivedDateTime ge {_odata_time(after)}"] if after else []
            if before:
                window.append(f"receivedDateTime lt {_odata_time(before)}")
            params = {"$select": select, "$top": PAGE, "$orderby": "receivedDateTime desc"}
            if window:
                params["$filter"] = " and ".join(window)
        ids: list[str] = []
        seen: set[str] = set()
        url: str | None = "/messages"
        while url and len(ids) < max_results:
            body = await self._get(url, params)
            page = body.get("value", [])
            newest_sent: datetime | None = None
            for m in page:
                received = _dt(m.get("receivedDateTime"))
                sent = _dt(m.get("sentDateTime")) or received
                if sent and (newest_sent is None or sent > newest_sent):
                    newest_sent = sent
                if received is None or m.get("isDraft") or m.get("parentFolderId") in hidden:
                    continue
                if (after and received < after) or (before and received >= before):
                    continue
                cid = m.get("conversationId")
                if cid and cid not in seen:
                    seen.add(cid)
                    ids.append(cid)
                    if len(ids) >= max_results:
                        break
            if kql and after and newest_sent and newest_sent < after - SENT_SLACK:
                break  # sorted by sent date: everything after this page is older still
            url, params = body.get("@odata.nextLink"), None
        return ids[:max_results]

    async def count_received(self, after: datetime, before: datetime, cap: int = 20_000) -> int:
        """Messages received in [after, before): ids only, sent mail and drafts excluded."""
        skip = await self._hidden(NOT_RECEIVED_FOLDERS)
        params: dict[str, Any] | None = {
            "$filter": (
                f"receivedDateTime ge {_odata_time(after)} "
                f"and receivedDateTime lt {_odata_time(before)}"
            ),
            "$select": "parentFolderId",
            "$top": 1000,
        }
        count, url = 0, "/messages"
        while url and count < cap:
            body = await self._get(url, params)
            count += sum(1 for m in body.get("value", []) if m.get("parentFolderId") not in skip)
            url, params = body.get("@odata.nextLink"), None
        return min(count, cap)

    async def new_mail(self, cursor: str | None) -> tuple[bool, str]:
        """Whether mail arrived since `cursor`, and the next cursor.

        The cursor is the newest `receivedDateTime` seen and the ids received at that
        second. Drafts, Junk Email and Deleted Items don't count; sent mail does (a reply
        can update a record). None starts from the newest message now."""
        since, seen = _parse_cursor(cursor)
        params: dict[str, Any] = {
            "$select": "id,receivedDateTime,parentFolderId,isDraft",
            "$orderby": "receivedDateTime desc",
            "$top": WATCH_PAGE if since else 1,
        }
        if since:
            params["$filter"] = f"receivedDateTime ge {_odata_time(since)}"
        page = (await self._get("/messages", params)).get("value", [])
        # To the second, like the cursor and the $filter.
        dated = [
            (d.replace(microsecond=0), m) for m in page if (d := _dt(m.get("receivedDateTime")))
        ]
        if not dated:
            return False, cursor if since and cursor else _cursor(datetime.now(UTC), [])
        newest = max(d for d, _ in dated)
        at_newest = [str(m.get("id")) for d, m in dated if d == newest and m.get("id")]
        if newest == since:
            at_newest = sorted(set(at_newest) | seen)
        nxt = _cursor(newest, at_newest)
        if since is None:
            return False, nxt
        hidden = await self._hidden()
        new = any(
            m.get("id") not in seen
            and not m.get("isDraft")
            and m.get("parentFolderId") not in hidden
            for _, m in dated
        )
        return new, nxt

    # ------------------------------------------------------------------ conversations

    async def _conversation(self, conversation_id: str, select: str) -> list[dict[str, Any]]:
        hidden = await self._hidden()
        escaped = conversation_id.replace("'", "''")
        params: dict[str, Any] | None = {
            "$filter": f"conversationId eq '{escaped}'",
            "$select": f"{select},isDraft,parentFolderId,receivedDateTime",
            "$top": PAGE,
        }
        out: list[dict[str, Any]] = []
        url: str | None = "/messages"
        while url and len(out) < 500:
            body = await self._get(url, params)
            out += body.get("value", [])
            url, params = body.get("@odata.nextLink"), None
        kept = [m for m in out if not m.get("isDraft") and m.get("parentFolderId") not in hidden]
        kept.sort(key=lambda m: m.get("receivedDateTime") or "")
        return kept

    async def _summary(self, conversation_id: str) -> ThreadSummary | None:
        try:
            msgs = await self._conversation(conversation_id, "from,subject,bodyPreview")
        except MailboxError:
            return None
        if not msgs:
            return None
        senders: list[str] = []
        for m in msgs:
            sender = _address(m.get("from"))
            if sender and sender not in senders:
                senders.append(sender)
        last = msgs[-1]
        return ThreadSummary(
            thread_id=conversation_id,
            subject=msgs[0].get("subject") or "",
            senders=senders[:5],
            last_date=_dt(last.get("receivedDateTime")) or datetime.now(UTC),
            message_count=len(msgs),
            snippet=last.get("bodyPreview") or "",
        )

    async def get_thread(self, thread_id: str) -> Thread:
        msgs = await self._conversation(
            thread_id, "id,subject,from,toRecipients,body,bodyPreview,hasAttachments"
        )
        if not msgs:
            raise MailboxError("not found")
        files = await asyncio.gather(
            *(self._attachment_names(m["id"]) if m.get("hasAttachments") else _none() for m in msgs)
        )
        messages = []
        for m, names in zip(msgs, files, strict=True):
            body = m.get("body") or {}
            text = body.get("content") or ""
            if (body.get("contentType") or "").lower() == "html":
                text = html_to_text(text)
            messages.append(
                Message(
                    message_id=m["id"],
                    sender=_address(m.get("from")),
                    to=[
                        r["emailAddress"]["address"]
                        for r in m.get("toRecipients") or []
                        if (r.get("emailAddress") or {}).get("address")
                    ],
                    date=_dt(m.get("receivedDateTime")) or datetime.now(UTC),
                    subject=m.get("subject") or "",
                    body=text.strip() or m.get("bodyPreview") or "",
                    attachments=names,
                )
            )
        return Thread(thread_id=thread_id, messages=messages)

    async def web_link(self, message_id: str | None, conversation_id: str) -> str | None:
        """Outlook on the web's link to `message_id`, else (gone from the mailbox) to the
        conversation's newest message; None when neither is there."""
        if message_id:
            try:
                body = await self._get(
                    f"/messages/{quote(message_id, safe='')}", {"$select": "webLink"}
                )
                link = body.get("webLink")
                if isinstance(link, str) and link.startswith("https://"):
                    return link
            except ReconnectRequired:
                raise
            except MailboxError:
                pass  # deleted, or an id Graph no longer knows: try the conversation
        for m in reversed(await self._conversation(conversation_id, "webLink")):
            link = m.get("webLink")
            if isinstance(link, str) and link.startswith("https://"):
                return link
        return None

    async def _attachment_names(self, message_id: str) -> list[str]:
        try:
            body = await self._get(
                f"/messages/{quote(message_id, safe='')}/attachments",
                {"$select": "name,isInline"},
            )
        except MailboxError:
            return []
        return [a["name"] for a in body.get("value", []) if a.get("name") and not a.get("isInline")]


async def _none() -> list[str]:
    return []


def _cursor(newest: datetime, ids: list[str]) -> str:
    """A new-mail cursor: the second of the newest message, then the ids received in it."""
    return " ".join([_odata_time(newest), *ids])


def _parse_cursor(cursor: str | None) -> tuple[datetime | None, set[str]]:
    if not cursor:
        return None, set()
    first, *ids = cursor.split(" ")
    try:
        return _dt(first), set(ids)
    except ValueError:
        return None, set()


def _endpoint(url: str) -> str:
    """The resource name only (`messages`, `mailFolders`): never ids or queries."""
    path = url.split("?", 1)[0].removeprefix(API).strip("/")
    return path.split("/", 1)[0] or "me"


def _retry_after(resp: httpx.Response, attempt: int) -> float:
    try:
        return min(float(resp.headers.get("Retry-After", "")), MAX_RETRY_AFTER_S)
    except ValueError:
        return 2.0 * (attempt + 1)
