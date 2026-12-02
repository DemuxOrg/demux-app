"""New-mail watch: Gmail and Outlook `new_mail` against mocked APIs, the watch queueing
syncs (app/services/mail_watch.py), and the pulse an open page polls."""

import asyncio

import httpx
from sqlalchemy import select

from app.mail.base import MailboxError
from app.mail.gmail import GmailMailbox
from app.mail.outlook import OutlookMailbox
from app.models import Run, RunKind, RunStatus, Workspace
from app.models.connection import MailConnection, MailProvider
from app.models.workspace import WorkspaceStatus
from app.services import runs
from app.services.mail_watch import BACKOFF_S, MailWatch
from tests.helpers import add_mailbox


class Tokens:
    async def get(self, force_refresh=False):
        return "token"


# ------------------------------------------------------------------ Gmail


def gmail(seen: list, *, history: list, current="200", next_page=False, expired=False):
    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path = request.url.path
        if path.endswith("/profile"):
            return httpx.Response(200, json={"historyId": current})
        assert path.endswith("/history")
        if expired:
            return httpx.Response(404, json={"error": {"code": 404}})
        body = {"historyId": current, "history": history}
        if next_page:
            body["nextPageToken"] = "p2"
        return httpx.Response(200, json=body)

    return handle


def added(*labels):
    return {"messagesAdded": [{"message": {"labelIds": list(labels)}}]}


async def _gmail_check(cursor, **kw):
    seen: list = []
    box = GmailMailbox(Tokens(), transport=httpx.MockTransport(gmail(seen, **kw)))
    try:
        return await box.new_mail(cursor), seen
    finally:
        await box.aclose()


async def test_gmail_first_check_only_takes_the_current_history_id():
    (new, cursor), seen = await _gmail_check(None, history=[added("INBOX")], current="150")
    assert (new, cursor) == (False, "150")
    assert [r.url.path.rsplit("/", 1)[-1] for r in seen] == ["profile"]


async def test_gmail_new_inbox_or_sent_mail_counts_but_drafts_and_spam_dont():
    (new, cursor), seen = await _gmail_check("150", history=[added("DRAFT"), added("SPAM")])
    assert (new, cursor) == (False, "200")
    params = seen[0].url.params
    assert params["startHistoryId"] == "150" and params["historyTypes"] == "messageAdded"
    assert "labelIds" in params["fields"] and "payload" not in params["fields"]
    for labels in (("INBOX", "UNREAD"), ("SENT",), ("CATEGORY_UPDATES",)):
        (new, _), _ = await _gmail_check("150", history=[added("DRAFT"), added(*labels)])
        assert new, labels


async def test_gmail_nothing_new_keeps_moving_the_cursor():
    (new, cursor), _ = await _gmail_check("150", history=[], current="151")
    assert (new, cursor) == (False, "151")


async def test_gmail_another_page_of_history_is_new_mail():
    (new, _), _ = await _gmail_check("150", history=[added("DRAFT")], next_page=True)
    assert new


async def test_gmail_expired_history_id_counts_as_new_mail_from_a_fresh_cursor():
    (new, cursor), _ = await _gmail_check("1", history=[], expired=True, current="900")
    assert (new, cursor) == (True, "900")


# ------------------------------------------------------------------ Outlook

FOLDERS = {"junkemail": "F-JUNK", "deleteditems": "F-DEL", "drafts": "F-DRAFTS"}


def msg(mid, received, folder="F-INBOX", draft=False):
    return {"id": mid, "receivedDateTime": received, "parentFolderId": folder, "isDraft": draft}


def graph(messages: list, seen: list):
    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path, q = request.url.path, request.url.params
        if path.startswith("/v1.0/me/mailFolders/"):
            name = path.rsplit("/", 1)[-1]
            if name in FOLDERS:
                return httpx.Response(200, json={"id": FOLDERS[name]})
            return httpx.Response(404, json={"error": {"code": "ErrorItemNotFound"}})
        assert path == "/v1.0/me/messages"
        assert q["$orderby"] == "receivedDateTime desc"
        assert set(q["$select"].split(",")) == {
            "id",
            "receivedDateTime",
            "parentFolderId",
            "isDraft",
        }
        rows = sorted(messages, key=lambda m: m["receivedDateTime"], reverse=True)
        flt = q.get("$filter", "")
        if flt:
            lo = flt.removeprefix("receivedDateTime ge ")
            rows = [m for m in rows if m["receivedDateTime"][:19] + "Z" >= lo]
        return httpx.Response(200, json={"value": rows[: int(q["$top"])]})

    return handle


async def test_outlook_new_mail_follows_received_dates_and_skips_hidden_folders():
    inbox = [msg("m1", "2026-12-02T10:00:00Z")]
    seen: list = []
    box = OutlookMailbox(Tokens(), transport=httpx.MockTransport(graph(inbox, seen)))
    try:

        def last_listing():
            return [r for r in seen if r.url.path == "/v1.0/me/messages"][-1].url.params

        new, cursor = await box.new_mail(None)
        assert not new and cursor == "2026-12-02T10:00:00Z m1"
        assert last_listing()["$top"] == "1" and "$filter" not in last_listing()

        assert await box.new_mail(cursor) == (False, cursor)  # the same message again
        assert last_listing()["$filter"] == "receivedDateTime ge 2026-12-02T10:00:00Z"

        inbox.append(msg("j1", "2026-12-02T10:00:05Z", folder="F-JUNK"))
        inbox.append(msg("d1", "2026-12-02T10:00:06Z", folder="F-DRAFTS", draft=True))
        new, cursor = await box.new_mail(cursor)
        assert not new and cursor == "2026-12-02T10:00:06Z d1"

        inbox.append(msg("m2", "2026-12-02T10:00:06Z"))  # same second as the draft
        new, cursor = await box.new_mail(cursor)
        assert new and cursor == "2026-12-02T10:00:06Z d1 m2"
        assert await box.new_mail(cursor) == (False, cursor)

        inbox.append(msg("s1", "2026-12-02T10:01:00.250Z", folder="F-SENT"))  # sent: counts
        new, cursor = await box.new_mail(cursor)
        assert new and cursor == "2026-12-02T10:01:00Z s1"
        assert await box.new_mail(cursor) == (False, cursor)  # sub-second: never twice
    finally:
        await box.aclose()


async def test_outlook_empty_mailbox_starts_from_now():
    box = OutlookMailbox(Tokens(), transport=httpx.MockTransport(graph([], [])))
    new, cursor = await box.new_mail(None)
    await box.aclose()
    assert not new and cursor.endswith("Z") and " " not in cursor


async def test_a_shared_client_stays_open_when_the_mailbox_closes():
    client = httpx.AsyncClient(transport=httpx.MockTransport(graph([], [])))
    box = OutlookMailbox(Tokens(), client=client)
    await box.aclose()
    assert not client.is_closed
    await client.aclose()


# ------------------------------------------------------------------ the watch


class Inbox:
    """A scripted inbox: `new` is what the next check reports."""

    def __init__(self):
        self.new = False
        self.error: Exception | None = None
        self.checks: list[str | None] = []
        self.closed = False

    async def new_mail(self, cursor):
        self.checks.append(cursor)
        if self.error:
            raise self.error
        n = len(self.checks)
        new, self.new = self.new, False
        return (new and cursor is not None), f"c{n}"

    async def aclose(self):
        self.closed = True


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def _watch(session_factory, boxes: dict, clock=None, recheck_s=45):
    def factory(ref):
        return boxes.setdefault(ref.id, Inbox())

    return MailWatch(
        session_factory=session_factory,
        mailbox_factory=factory,
        clock=clock or Clock(),
        recheck_s=recheck_s,
    )


async def _ready(session, user, provider=MailProvider.GMAIL, name="w") -> Workspace:
    ws = Workspace(
        user_id=user.id,
        name=name,
        prompt=name,
        status=WorkspaceStatus.READY,
        config={"queries": ["order"]},
        mail_provider=provider,
    )
    session.add(ws)
    await session.flush()
    return ws


async def _syncs(session, ws) -> list[Run]:
    return list(
        await session.scalars(
            select(Run).where(Run.workspace_id == ws.id, Run.kind == RunKind.SYNC)
        )
    )


async def test_new_mail_queues_a_sync_for_every_workspace_reading_the_inbox(
    session, session_factory, dev_user
):
    gmail_conn = await add_mailbox(session, dev_user.id)
    a = await _ready(session, dev_user, name="a")
    b = await _ready(session, dev_user, name="b")
    outlook_ws = await _ready(session, dev_user, MailProvider.OUTLOOK, name="o")
    outlook_conn = await add_mailbox(session, dev_user.id, MailProvider.OUTLOOK)
    boxes: dict = {}
    watch = _watch(session_factory, boxes)

    assert await watch.tick() == 0  # first look: a cursor only
    assert set(boxes) == {gmail_conn.id, outlook_conn.id}
    assert boxes[gmail_conn.id].checks == [None]

    boxes[gmail_conn.id].new = True
    assert await watch.tick() == 2
    assert boxes[gmail_conn.id].checks == [None, "c1"]  # one check for both workspaces
    assert [r.status for r in await _syncs(session, a)] == [RunStatus.QUEUED]
    assert [r.status for r in await _syncs(session, b)] == [RunStatus.QUEUED]
    assert await _syncs(session, outlook_ws) == []  # its inbox had nothing new

    assert await watch.tick() == 0  # nothing new: nothing more queued
    assert len(await _syncs(session, a)) == 1
    await watch.aclose()
    assert all(box.closed for box in boxes.values())


async def test_mail_during_a_running_sync_gets_a_sync_after_it(session, session_factory, dev_user):
    conn = await add_mailbox(session, dev_user.id)
    ws = await _ready(session, dev_user)
    boxes: dict = {}
    watch = _watch(session_factory, boxes, recheck_s=0)
    await watch.tick()
    running = await runs.enqueue(session, ws.id, RunKind.SYNC)
    await runs.claim_next(session)

    boxes[conn.id].new = True
    assert await watch.tick() == 0  # it may have searched before the mail arrived
    assert [r.id for r in await _syncs(session, ws)] == [running.id]

    running.status = RunStatus.DONE
    await session.flush()
    assert await watch.tick() == 1
    assert len(await _syncs(session, ws)) == 2


async def test_one_recheck_after_the_last_new_mail(session, session_factory, dev_user):
    conn = await add_mailbox(session, dev_user.id)
    ws = await _ready(session, dev_user)
    boxes: dict = {}
    clock = Clock()
    watch = _watch(session_factory, boxes, clock=clock, recheck_s=45)
    await watch.tick()
    boxes[conn.id].new = True
    assert await watch.tick() == 1

    async def finish_syncs():
        for r in await _syncs(session, ws):
            r.status = RunStatus.DONE
        await session.flush()

    await finish_syncs()
    clock.t += 30
    assert await watch.tick() == 0  # not yet
    clock.t += 20
    assert await watch.tick() == 1  # 45 s after the new mail: the recheck
    await finish_syncs()
    clock.t += 100
    assert await watch.tick() == 0  # only one
    assert len(await _syncs(session, ws)) == 2


async def test_a_failing_inbox_rests_for_a_minute(session, session_factory, dev_user):
    conn = await add_mailbox(session, dev_user.id)
    await _ready(session, dev_user)
    boxes: dict = {}
    clock = Clock()
    watch = _watch(session_factory, boxes, clock=clock)
    await watch.tick()
    boxes[conn.id].error = MailboxError("Gmail is unreachable")
    await watch.tick()
    await watch.tick()
    assert len(boxes[conn.id].checks) == 2  # skipped while resting
    boxes[conn.id].error = None
    clock.t += BACKOFF_S
    await watch.tick()
    assert len(boxes[conn.id].checks) == 3


async def test_only_readable_inboxes_of_ready_workspaces_with_access_are_watched(
    session, session_factory, dev_user
):
    conn = await add_mailbox(session, dev_user.id)
    building = await _ready(session, dev_user)
    building.status = WorkspaceStatus.BUILDING
    await session.flush()
    assert await runs.watched_inboxes(session) == {}

    building.status = WorkspaceStatus.READY
    await session.flush()
    watched = await runs.watched_inboxes(session)
    assert [(ref.id, ref.provider, ids) for ref, ids in watched.items()] == [
        (conn.id, MailProvider.GMAIL, [building.id])
    ]

    (await session.get(MailConnection, conn.id)).needs_reconnect = True
    await session.flush()
    assert await runs.watched_inboxes(session) == {}


async def test_no_access_no_watch(session, dev_user, no_access):
    await add_mailbox(session, dev_user.id)
    await _ready(session, dev_user)
    assert await runs.watched_inboxes(session) == {}


async def test_a_workspace_that_left_the_watch_is_forgotten(session, session_factory, dev_user):
    conn = await add_mailbox(session, dev_user.id)
    ws = await _ready(session, dev_user)
    boxes: dict = {}
    watch = _watch(session_factory, boxes)
    await watch.tick()
    await runs.enqueue(session, ws.id, RunKind.EDIT)  # holds the sync back
    boxes[conn.id].new = True
    assert await watch.tick() == 0
    ws.status = WorkspaceStatus.FAILED  # leaves the watch with a sync still due
    await session.flush()
    await watch.tick()
    assert boxes[conn.id].closed
    assert await _syncs(session, ws) == []


async def test_worker_nap_ends_when_the_watch_queues_a_sync():
    from app.worker import Worker

    worker = Worker()
    worker.wake.set()
    await asyncio.wait_for(worker.nap(30), timeout=2)
    assert not worker.wake.is_set()


# ------------------------------------------------------------------ pulse

URL = "/api/v1/workspaces"


async def test_pulse_reports_versions_and_the_active_run(client, session, other_client):
    ws = (await client.post(URL, json={"prompt": "Track invoices"})).json()
    pulse = (await client.get(f"{URL}/{ws['short_id']}/pulse")).json()
    w = await session.get(Workspace, ws["id"])
    build = await runs.active_run(session, w.id)
    assert pulse == {
        "status": w.status.value,
        "data_version": w.data_version,
        "app_version": w.app_version,
        "last_synced_at": None,
        "active_run_id": str(build.id),
    }
    resp = await other_client.get(f"{URL}/{ws['id']}/pulse")
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "not_found"
