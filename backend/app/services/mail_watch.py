"""New-mail watch: a new email starts its workspace's sync within seconds.

The worker calls `MailWatch.tick()` every MAIL_WATCH_SECONDS. Each tick:
- lists the inboxes ready workspaces read (readable connections of users with access,
  `runs.watched_inboxes`). Each inbox is opened once and kept: one shared HTTP client
  (keep-alive), and each mailbox keeps its access token until it expires;
- asks each inbox "anything new since last time?" (`new_mail`: a Gmail history id, an
  Outlook received date; one small request, no email read, no LLM);
- for new mail, queues a sync for every workspace reading that inbox, and one more
  MAIL_WATCH_RECHECK_SECONDS after the last new mail, which finds an email the
  provider's search hadn't indexed yet. A workspace with another run going gets its sync
  once that run ends (`runs.enqueue_sync`).

The first check of an inbox only takes a cursor: mail that arrived while the worker was
down waits for the scheduled sync (SYNC_INTERVAL_MIN), which stays the safety net.
Cursors live in memory. An inbox whose check fails is left alone for a minute.

Logs ids and counts only.
"""

import asyncio
import logging
import time
import uuid
from collections.abc import Callable
from typing import Any

import httpx

from app.core.config import settings
from app.db.session import SessionLocal
from app.mail.base import MailboxError
from app.services import connections, runs
from app.services.connections import ConnectionRef

logger = logging.getLogger(__name__)

BACKOFF_S = 60.0  # an inbox whose check failed is skipped this long
CHECK_TIMEOUT_S = 20.0  # one slow inbox never holds up the others for longer


class MailWatch:
    def __init__(
        self,
        *,
        session_factory=SessionLocal,
        mailbox_factory: Callable[[ConnectionRef], Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
        recheck_s: float | None = None,
        concurrency: int | None = None,
    ):
        self._session_factory = session_factory
        self._mailbox_factory = mailbox_factory or self._open
        self._clock = clock
        self._recheck_s = settings.MAIL_WATCH_RECHECK_SECONDS if recheck_s is None else recheck_s
        self._sem = asyncio.Semaphore(concurrency or settings.MAIL_WATCH_CONCURRENCY)
        self._client: httpx.AsyncClient | None = None
        self._boxes: dict[uuid.UUID, Any] = {}  # connection id → its open mailbox
        self._cursors: dict[uuid.UUID, str] = {}
        self._resting: dict[uuid.UUID, float] = {}  # connection id → skipped until
        self._due_now: set[uuid.UUID] = set()  # workspaces whose sync is due
        self._recheck: dict[uuid.UUID, float] = {}  # workspace → when its recheck is due

    def _open(self, ref: ConnectionRef) -> Any:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=15)
        return connections.open_mailbox(ref, self._session_factory, client=self._client)

    async def tick(self) -> int:
        """One round. Returns how many workspaces now have a sync queued."""
        async with self._session_factory() as s:
            watched = await runs.watched_inboxes(s)
        await self._forget({ref.id for ref in watched})
        now = self._clock()
        refs = [r for r in watched if self._resting.get(r.id, 0.0) <= now]
        found = await asyncio.gather(*(self._check(r) for r in refs))
        now = self._clock()
        new = [r for r, f in zip(refs, found, strict=True) if f]
        for ref in new:
            for ws_id in watched[ref]:
                self._due_now.add(ws_id)
                if self._recheck_s > 0:
                    self._recheck[ws_id] = now + self._recheck_s
        if new:
            logger.info("new mail in %s inboxes", len(new))
        return await self._queue({w for ids in watched.values() for w in ids}, now)

    async def _check(self, ref: ConnectionRef) -> bool:
        box = self._boxes.get(ref.id)
        if box is None:
            box = self._boxes[ref.id] = self._mailbox_factory(ref)
        check = getattr(box, "new_mail", None)
        if check is None:
            return False
        async with self._sem:
            try:
                new, cursor = await asyncio.wait_for(
                    check(self._cursors.get(ref.id)), timeout=CHECK_TIMEOUT_S
                )
            except (MailboxError, TimeoutError) as e:  # ReconnectRequired included
                logger.info("new-mail check failed connection=%s (%s)", ref.id, type(e).__name__)
                self._resting[ref.id] = self._clock() + BACKOFF_S
                return False
            except Exception:  # noqa: BLE001 - one inbox never stops the watch
                logger.exception("new-mail check crashed connection=%s", ref.id)
                self._resting[ref.id] = self._clock() + BACKOFF_S
                return False
        self._resting.pop(ref.id, None)
        self._cursors[ref.id] = cursor
        return new

    async def _queue(self, live: set[uuid.UUID], now: float) -> int:
        """Queue the due syncs. Workspaces no longer watched (deleted, paused, inbox
        disconnected) are forgotten."""
        self._due_now &= live
        self._recheck = {w: t for w, t in self._recheck.items() if w in live}
        due = self._due_now | {w for w, t in self._recheck.items() if t <= now}
        queued = 0
        for ws_id in sorted(due):
            async with self._session_factory() as s:
                ok = await runs.enqueue_sync(s, ws_id)
                await s.commit()
            if not ok:  # another run is going: ask again next tick
                continue
            queued += 1
            self._due_now.discard(ws_id)
            if self._recheck.get(ws_id, now + 1) <= now:
                del self._recheck[ws_id]
        return queued

    async def _forget(self, keep: set[uuid.UUID]) -> None:
        for conn_id in [c for c in self._boxes if c not in keep]:
            box = self._boxes.pop(conn_id)
            self._cursors.pop(conn_id, None)
            self._resting.pop(conn_id, None)
            aclose = getattr(box, "aclose", None)
            if aclose:
                await aclose()

    async def aclose(self) -> None:
        await self._forget(set())
        if self._client is not None:
            await self._client.aclose()
