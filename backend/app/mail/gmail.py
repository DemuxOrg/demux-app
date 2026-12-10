"""Gmail mailbox (read-only) over the Gmail REST API v1 with httpx.

- `search`: `users.threads.list` with `q` (plus `after:`/`before:` as Unix seconds), then
  `users.threads.get?format=metadata` per thread for the summary.
- `get_thread`: `users.threads.get?format=full`; body is text/plain, falling back to
  stripped text/html. Attachments: file names only.
- `count_received`: `users.messages.list` ids only (admin usage stats); no message is
  fetched.
- `new_mail`: the new-mail watch (app/services/mail_watch.py): `users.history.list` of
  added messages since a history id, label ids only; drafts, spam, trash and chats don't
  count. No message is fetched.

Access tokens come from a provider with `get(force_refresh=False)`; on a 401 the token is
refreshed once. Never logs content.
"""

import asyncio
import base64
import logging
import time
from datetime import UTC, datetime
from email.utils import getaddresses
from typing import Any, Protocol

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

logger = logging.getLogger(__name__)

API = "https://gmail.googleapis.com/gmail/v1/users/me"
SLOW_MS = 5000  # requests slower than this are logged (endpoint and time only)
# Added messages with any of these labels are not new mail for the watch.
NOT_NEW_LABELS = frozenset({"DRAFT", "SPAM", "TRASH", "CHAT"})


# 403s that are not about the user's grant: they never ask the user to reconnect.
NOT_THE_USERS_403 = {
    "dailyLimitExceeded",
    "quotaExceeded",
    "accessNotConfigured",
    "SERVICE_DISABLED",
}


def _reason(resp: httpx.Response) -> str | None:
    """Google's reason for a failed request (`rateLimitExceeded`, `failedPrecondition`),
    never its message."""
    try:
        error = resp.json().get("error") or {}
        first = (error.get("errors") or [{}])[0]
        return first.get("reason") or error.get("status")
    except (ValueError, AttributeError, IndexError, TypeError):
        return None


class TokenProvider(Protocol):
    async def get(self, force_refresh: bool = False) -> str: ...


def _b64(data: str) -> str:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")


def _headers(payload: dict[str, Any]) -> dict[str, str]:
    return {h["name"].lower(): h["value"] for h in payload.get("headers", [])}


def _walk(part: dict[str, Any], plain: list[str], htmls: list[str], files: list[str]) -> None:
    mime = part.get("mimeType", "")
    body = part.get("body", {}) or {}
    if part.get("filename"):
        files.append(part["filename"])
    elif mime == "text/plain" and body.get("data"):
        plain.append(_b64(body["data"]))
    elif mime == "text/html" and body.get("data"):
        htmls.append(_b64(body["data"]))
    for sub in part.get("parts", []) or []:
        _walk(sub, plain, htmls, files)


def parse_message(raw: dict[str, Any]) -> Message:
    payload = raw.get("payload", {})
    headers = _headers(payload)
    plain: list[str] = []
    htmls: list[str] = []
    files: list[str] = []
    _walk(payload, plain, htmls, files)
    body = "\n".join(plain).strip() or html_to_text("\n".join(htmls))
    if not body:
        body = raw.get("snippet", "")
    to = [addr for _, addr in getaddresses([headers.get("to", "")]) if addr]
    date = datetime.fromtimestamp(int(raw.get("internalDate", "0")) / 1000, tz=UTC)
    return Message(
        message_id=raw["id"],
        sender=headers.get("from", ""),
        to=to,
        date=date,
        subject=headers.get("subject", ""),
        body=body,
        attachments=files,
    )


class GmailMailbox:
    def __init__(
        self,
        tokens: TokenProvider,
        *,
        # Gmail allows ~25 threads.get per second per user; 429s are retried below.
        concurrency: int = 16,
        transport: httpx.AsyncBaseTransport | None = None,
        client: httpx.AsyncClient | None = None,
    ):
        """`client`: a shared HTTP client (the mail watch keeps one for every inbox); it
        stays open when this mailbox is closed."""
        self._tokens = tokens
        self._sem = asyncio.Semaphore(concurrency)
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=30, transport=transport)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def _get(self, path: str, params: dict[str, Any] | list[tuple[str, Any]]) -> Any:
        async with self._sem:
            started = time.monotonic()
            try:
                return await self._request(path, params)
            finally:
                ms = int((time.monotonic() - started) * 1000)
                if ms > SLOW_MS:  # the endpoint only: never the query or ids
                    logger.info("slow gmail request %s ms=%s", path.split("/")[1], ms)

    async def _request(self, path: str, params: dict[str, Any] | list[tuple[str, Any]]) -> Any:
        endpoint = path.split("/")[1]  # `threads`, `history`: never an id
        last = "no answer"
        refresh = False  # only after a 401: a retried 429 or 5xx keeps its token
        for attempt in range(3):
            token = await self._tokens.get(force_refresh=refresh)
            try:
                resp = await self._client.get(
                    f"{API}{path}", params=params, headers={"Authorization": f"Bearer {token}"}
                )
            except httpx.TransportError as e:
                if attempt == 2:
                    raise MailboxError(
                        f"Gmail is unreachable ({endpoint}, {type(e).__name__})"
                    ) from e
                await asyncio.sleep(1 + attempt)
                continue
            if resp.status_code == 401:
                if refresh:
                    raise ReconnectRequired("gmail rejected the token")
                refresh = True
                continue
            if resp.status_code == 404:
                raise NotFound("not found")
            if resp.status_code in (429, 500, 502, 503, 504):
                last = failure(resp.status_code, _reason(resp))
                await asyncio.sleep(2 * (attempt + 1))
                continue
            if resp.status_code == 403:
                if "ratelimit" in resp.text.lower().replace("_", ""):
                    last = failure(resp.status_code, _reason(resp))
                    await asyncio.sleep(2 * (attempt + 1))
                    continue
                reason = _reason(resp)
                if reason in NOT_THE_USERS_403:
                    # A quota or Demux's Google project: reconnecting would not help.
                    raise MailboxError(
                        f"Gmail refused the request ({endpoint}, {failure(403, reason)})"
                    )
                raise ReconnectRequired("gmail access denied (scope missing?)")
            if resp.status_code >= 400:
                # e.g. 400 for a query Gmail cannot parse: the caller reports it to
                # the agent instead of failing the whole run.
                reason = failure(resp.status_code, _reason(resp))
                raise MailboxError(f"Gmail rejected the request ({endpoint}, {reason})")
            return resp.json()
        raise MailboxError(f"Gmail kept failing ({endpoint}, {last})")

    async def search(
        self,
        query: str,
        max_results: int = 25,
        after: datetime | None = None,
        before: datetime | None = None,
    ) -> list[ThreadSummary]:
        ids = await self.search_ids(query, max_results, after, before)
        summaries = await asyncio.gather(*(self._summary(t) for t in ids))
        return [s for s in summaries if s is not None]

    async def search_ids(
        self,
        query: str,
        max_results: int = 25,
        after: datetime | None = None,
        before: datetime | None = None,
    ) -> list[str]:
        """Thread ids only (newest first), without fetching metadata."""
        q = f"({query})" if query.strip() else ""
        if after:
            q += f" after:{int(after.timestamp())}"
        if before:
            q += f" before:{int(before.timestamp())}"
        ids: list[str] = []
        page_token = None
        while len(ids) < max_results:
            params: dict[str, Any] = {"q": q, "maxResults": min(100, max_results - len(ids))}
            if page_token:
                params["pageToken"] = page_token
            body = await self._get("/threads", params)
            ids += [t["id"] for t in body.get("threads", [])]
            page_token = body.get("nextPageToken")
            if not page_token:
                break
        return ids[:max_results]

    async def search_ids_any(
        self,
        queries: list[str],
        max_results: int = 25,
        after: datetime | None = None,
    ) -> list[str]:
        """Threads matching any of `queries`, newest first, in one search: Gmail ranks the
        union itself, so a build fetches only the threads it keeps."""
        combined = " OR ".join(f"({q})" for q in queries if q.strip())
        return await self.search_ids(combined, max_results, after)

    async def count_received(self, after: datetime, before: datetime, cap: int = 20_000) -> int:
        """Messages received in [after, before): ids only, sent mail and chats excluded."""
        span = f"after:{int(after.timestamp())} before:{int(before.timestamp())}"
        q = f"-in:sent -in:chats -in:draft {span}"
        count, page_token = 0, None
        while count < cap:
            params: dict[str, Any] = {
                "q": q,
                "maxResults": 500,
                "fields": "messages/id,nextPageToken",
            }
            if page_token:
                params["pageToken"] = page_token
            body = await self._get("/messages", params)
            count += len(body.get("messages", []))
            page_token = body.get("nextPageToken")
            if not page_token:
                break
        return min(count, cap)

    async def new_mail(self, cursor: str | None) -> tuple[bool, str]:
        """Whether mail arrived since `cursor` (a Gmail history id), and the next cursor.

        One `history.list` of added messages (label ids only). A history id Gmail no
        longer keeps (about a week) counts as new mail, from a fresh cursor."""
        if cursor is None:
            return False, await self._history_id()
        try:
            body = await self._get(
                "/history",
                {
                    "startHistoryId": cursor,
                    "historyTypes": "messageAdded",
                    "maxResults": 100,
                    "fields": "history(messagesAdded(message(labelIds))),historyId,nextPageToken",
                },
            )
        except NotFound:
            return True, await self._history_id()
        added = [
            set((a.get("message") or {}).get("labelIds") or [])
            for h in body.get("history", [])
            for a in h.get("messagesAdded", [])
        ]
        # More pages: plenty arrived. The response's historyId is the mailbox's current one.
        new = bool(body.get("nextPageToken")) or any(
            not labels & NOT_NEW_LABELS for labels in added
        )
        return new, str(body.get("historyId") or cursor)

    async def _history_id(self) -> str:
        body = await self._get("/profile", {"fields": "historyId"})
        return str(body["historyId"])

    async def _summary(self, thread_id: str) -> ThreadSummary | None:
        params = [
            ("format", "metadata"),
            ("metadataHeaders", "From"),
            ("metadataHeaders", "Subject"),
        ]
        try:
            body = await self._get(f"/threads/{thread_id}", params)
        except MailboxError:
            return None
        msgs = body.get("messages", [])
        if not msgs:
            return None
        senders: list[str] = []
        for m in msgs:
            sender = _headers(m.get("payload", {})).get("from", "")
            if sender and sender not in senders:
                senders.append(sender)
        last = msgs[-1]
        return ThreadSummary(
            thread_id=thread_id,
            subject=_headers(msgs[0].get("payload", {})).get("subject", ""),
            senders=senders[:5],
            last_date=datetime.fromtimestamp(int(last.get("internalDate", "0")) / 1000, tz=UTC),
            message_count=len(msgs),
            snippet=last.get("snippet", ""),
        )

    async def get_thread(self, thread_id: str) -> Thread:
        body = await self._get(f"/threads/{thread_id}", {"format": "full"})
        messages = [parse_message(m) for m in body.get("messages", [])]
        messages.sort(key=lambda m: m.date)
        return Thread(thread_id=thread_id, messages=messages)
