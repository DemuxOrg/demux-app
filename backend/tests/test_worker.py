"""Worker: claiming (one run per workspace) and executing runs against the DB."""

from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.agent.context import BudgetExceeded
from app.models import Change, LLMCall, ProcessedMessage, Run, RunKind, RunStatus, Workspace
from app.services import runs
from app.services.workspaces import create_workspace, delete_workspace
from app.worker import execute_run
from tests.helpers import SMALL_MAILBOX, ScriptedLLM, add_mailbox, dt
from tests.test_flows import DESIGN_TURNS, GOOD_STUDIO_APP, build_llm


async def test_claim_one_run_per_workspace(session, dev_user):
    ws = await create_workspace(session, dev_user.id, "orders")
    await add_mailbox(session, dev_user.id)
    ws2 = await create_workspace(session, dev_user.id, "other")
    # A second run queued for ws behind the build (as if the build finished enqueueing).
    session.add(Run(workspace_id=ws.id, kind=RunKind.SYNC, status=RunStatus.QUEUED))
    await session.flush()
    first = await runs.claim_next(session)
    second = await runs.claim_next(session)
    third = await runs.claim_next(session)
    assert {first.workspace_id, second.workspace_id} == {ws.id, ws2.id}
    assert third is None  # ws's sync waits for its running build


async def test_a_build_interrupted_by_a_restart_fails_its_workspace(session, dev_user):
    """A deploy restarts the worker mid-build: the run is failed, and so is the workspace,
    which would otherwise show "Building" forever with no run behind it (and never sync)."""
    from app.models import WorkspaceStatus

    await add_mailbox(session, dev_user.id)
    ws = await create_workspace(session, dev_user.id, "orders")
    claimed = await runs.claim_next(session)
    assert claimed is not None and claimed.kind == RunKind.BUILD

    assert await runs.fail_stale_running(session) == 1
    await session.refresh(ws)
    assert ws.status == WorkspaceStatus.FAILED
    assert ws.last_error  # the failed view explains it and offers Try again
    assert (await session.get(Run, claimed.id)).status == RunStatus.FAILED


async def test_a_sync_interrupted_by_a_restart_keeps_its_workspace_ready(session, dev_user):
    from app.models import WorkspaceStatus

    await add_mailbox(session, dev_user.id)
    ws = await create_workspace(session, dev_user.id, "orders", enqueue_build=False)
    ws.status = WorkspaceStatus.READY
    session.add(Run(workspace_id=ws.id, kind=RunKind.SYNC, status=RunStatus.RUNNING))
    await session.flush()

    assert await runs.fail_stale_running(session) == 1
    await session.refresh(ws)
    assert ws.status == WorkspaceStatus.READY


async def test_execute_build_then_sync(session, session_factory, dev_user):
    from app.mail.fake import FakeMailbox

    box = FakeMailbox.from_file(SMALL_MAILBOX, now=dt("2026-10-16T00:00:00Z"))
    ws = await create_workspace(session, dev_user.id, "track orders")
    run = await runs.claim_next(session)
    llm = build_llm()
    await execute_run(
        run.id,
        llm=llm,
        mailbox_factory=lambda _uid: box,
        session_factory=session_factory,
        now=dt("2026-10-16T00:00:00Z"),
    )
    await session.refresh(run)
    await session.refresh(ws)
    assert run.status == RunStatus.DONE, run.error
    assert ws.status == "ready" and ws.app_html == GOOD_STUDIO_APP and ws.data["order"]
    assert ws.data_version >= 1 and ws.app_version == 1
    assert run.input_tokens > 0 and float(run.cost_usd) > 0
    assert any(e["label"].startswith("Saved") for e in run.events)
    n_changes = await session.scalar(select(func.count()).select_from(Change))
    assert n_changes == len(ws.data["order"])
    assert await session.scalar(select(func.count()).select_from(ProcessedMessage)) == 7

    # Sync with nothing new: no LLM call, run kept as "No new emails".
    sync = await runs.enqueue(session, ws.id, RunKind.SYNC)
    await runs.claim_next(session)
    empty = ScriptedLLM([])
    await execute_run(
        sync.id,
        llm=empty,
        mailbox_factory=lambda _uid: box,
        session_factory=session_factory,
        now=dt("2026-10-16T00:10:00Z"),
    )
    await session.refresh(sync)
    assert sync.summary == "No new emails" and empty.calls == []


async def test_cannot_build_fails_workspace(session, session_factory, dev_user):
    from app.mail.fake import FakeMailbox

    box = FakeMailbox.from_file(SMALL_MAILBOX)
    ws = await create_workspace(session, dev_user.id, "my heart rate")
    run = await runs.claim_next(session)
    llm = ScriptedLLM([[("finish", {"summary": "CANNOT_BUILD: heart rate is not in email."})]])
    await execute_run(
        run.id, llm=llm, mailbox_factory=lambda _u: box, session_factory=session_factory
    )
    await session.refresh(ws)
    await session.refresh(run)
    assert run.status == RunStatus.FAILED and ws.status == "failed"
    assert ws.last_error == "heart rate is not in email."
    w = await session.get(Workspace, ws.id)
    assert w is not None


NAMED_DESIGN = [
    [("set_name", {"name": "Track Every Online Order"})],  # too long: retried
    [("set_name", {"name": '"Online Orders."'})],
    *DESIGN_TURNS,
]


async def test_build_names_the_workspace(session, session_factory, dev_user):
    ws = await create_workspace(session, dev_user.id, "show me all my online orders please")
    assert ws.name == "show me all my online orders please"  # until the build names it
    from app.mail.fake import FakeMailbox

    box = FakeMailbox.from_file(SMALL_MAILBOX, now=dt("2026-10-16T00:00:00Z"))
    run = await runs.claim_next(session)
    await execute_run(
        run.id,
        llm=build_llm(design=NAMED_DESIGN),
        mailbox_factory=lambda _uid: box,
        session_factory=session_factory,
        now=dt("2026-10-16T00:00:00Z"),
    )
    await session.refresh(ws)
    await session.refresh(run)
    assert run.status == RunStatus.DONE, run.error
    assert ws.name == "Online Orders"  # >3 words rejected; quotes and dot stripped


async def test_build_keeps_a_name_the_user_chose(session, session_factory, dev_user):
    from app.mail.fake import FakeMailbox

    ws = await create_workspace(session, dev_user.id, "track orders")
    ws.name = "My Shopping"  # renamed before the build got to it
    await session.flush()
    box = FakeMailbox.from_file(SMALL_MAILBOX, now=dt("2026-10-16T00:00:00Z"))
    run = await runs.claim_next(session)
    await execute_run(
        run.id,
        llm=build_llm(design=NAMED_DESIGN),
        mailbox_factory=lambda _uid: box,
        session_factory=session_factory,
        now=dt("2026-10-16T00:00:00Z"),
    )
    await session.refresh(ws)
    await session.refresh(run)
    assert run.status == RunStatus.DONE, run.error
    assert ws.name == "My Shopping"


async def test_no_scheduled_sync_without_a_readable_mailbox(session, dev_user):
    from app.models import MailProvider
    from app.models.workspace import WorkspaceStatus
    from app.services import connections

    ws = Workspace(user_id=dev_user.id, name="orders", prompt="orders")
    ws.status = WorkspaceStatus.READY
    ws.mail_provider = MailProvider.OUTLOOK
    session.add(ws)
    await session.flush()
    assert ws.id not in await runs.workspaces_due_for_sync(session, 10)  # not connected
    conn = await add_mailbox(session, dev_user.id, MailProvider.OUTLOOK)
    assert ws.id in await runs.workspaces_due_for_sync(session, 10)
    conn.needs_reconnect = True
    await session.flush()
    assert ws.id not in await runs.workspaces_due_for_sync(session, 10)
    conn.needs_reconnect = False
    await connections.disconnect(session, dev_user.id, conn.id)
    assert ws.id not in await runs.workspaces_due_for_sync(session, 10)


async def test_a_failed_sync_waits_the_interval_before_the_next_scheduled_one(session, dev_user):
    """A failed sync leaves `last_synced_at` old. Without this, the scheduler (every
    minute) queued the same failing sync again each minute, LLM calls included."""
    from datetime import UTC, datetime, timedelta

    from app.models import MailProvider
    from app.models.workspace import WorkspaceStatus

    ws = Workspace(user_id=dev_user.id, name="orders", prompt="orders")
    ws.status = WorkspaceStatus.READY
    ws.mail_provider = MailProvider.GMAIL
    ws.last_synced_at = datetime.now(UTC) - timedelta(hours=2)
    session.add(ws)
    await session.flush()
    assert ws.id in await runs.workspaces_due_for_sync(session, 10)

    failed = Run(workspace_id=ws.id, kind=RunKind.SYNC, status=RunStatus.FAILED, input={})
    failed.finished_at = datetime.now(UTC) - timedelta(minutes=1)
    session.add(failed)
    await session.flush()
    assert ws.id not in await runs.workspaces_due_for_sync(session, 10)

    failed.finished_at = datetime.now(UTC) - timedelta(minutes=11)
    await session.flush()
    assert ws.id in await runs.workspaces_due_for_sync(session, 10)


def _llm_call(user_id, cost: float, phase: str = "design", **ids) -> LLMCall:
    zero = Decimal(0)
    return LLMCall(
        user_id=user_id,
        phase=phase,
        model="m",
        provider="p",
        input_price=zero,
        cached_input_price=zero,
        output_price=zero,
        cost_usd=Decimal(str(cost)),
        status="ok",
        **ids,
    )


async def test_daily_budget_survives_deleting_a_workspace(session, session_factory, dev_user):
    """Runs are deleted with their workspace; today's spend must not be."""
    ws1 = await create_workspace(session, dev_user.id, "first")
    run1 = await runs.active_run(session, ws1.id)
    run1.cost_usd = Decimal("14.5")
    session.add(_llm_call(dev_user.id, 14.5, run_id=run1.id, workspace_id=ws1.id))
    await session.flush()
    await delete_workspace(session, dev_user.id, ws1.id)

    ws2 = await create_workspace(session, dev_user.id, "second")
    run2 = await runs.active_run(session, ws2.id)
    session.add(_llm_call(dev_user.id, 1.0, run_id=run2.id, workspace_id=ws2.id))
    await session.flush()
    persister = runs.DbPersister(session_factory, ws2.id, run2.id, dev_user.id)
    with pytest.raises(BudgetExceeded, match="Today"):
        await persister.add_usage(10, 10, 1.0)


async def test_daily_budget_ignores_staff_spending(session, dev_user):
    """Demo seeds and evals are billed to the admin who ran them, not to their budget."""
    session.add(_llm_call(dev_user.id, 20.0, phase="seed"))
    session.add(_llm_call(dev_user.id, 30.0, phase="eval"))
    session.add(_llm_call(dev_user.id, 1.25))
    await session.flush()
    assert await runs.spent_today(session, dev_user.id) == pytest.approx(1.25)


async def test_deleted_run_is_stopped(session, session_factory, dev_user):
    """Cancelling a build deletes its workspace; the worker then stops the run's task
    (no more LLM spend), and leaves the others alone."""
    import asyncio

    from app.worker import Worker

    gone = await create_workspace(session, dev_user.id, "cancel me")
    kept = await create_workspace(session, dev_user.id, "keep me")
    gone_run = await runs.active_run(session, gone.id)
    kept_run = await runs.active_run(session, kept.id)
    worker = Worker()
    worker.running = {
        gone_run.id: asyncio.create_task(asyncio.sleep(60)),
        kept_run.id: asyncio.create_task(asyncio.sleep(60)),
    }
    assert await worker.stop_deleted_runs(session_factory) == 0

    await delete_workspace(session, dev_user.id, gone.id)
    assert await worker.stop_deleted_runs(session_factory) == 1
    await asyncio.sleep(0)
    assert worker.running[gone_run.id].cancelled()
    assert not worker.running[kept_run.id].done()
    worker.running[kept_run.id].cancel()


async def test_a_run_reads_its_own_workspaces_mailbox(session, session_factory, dev_user):
    """Gmail in one workspace, Outlook in the other: a sync opens only the inbox its
    workspace reads, and an expired Outlook marks only that connection for reconnecting."""
    from app.mail.base import ReconnectRequired
    from app.models import MailConnection, MailProvider
    from app.models.workspace import WorkspaceStatus

    def ready(provider):
        return Workspace(
            user_id=dev_user.id,
            name=provider.value,
            prompt=provider.value,
            status=WorkspaceStatus.READY,
            config={"queries": ["order"]},
            mail_provider=provider,
        )

    gmail_ws, outlook_ws = ready(MailProvider.GMAIL), ready(MailProvider.OUTLOOK)
    session.add_all([gmail_ws, outlook_ws])
    await session.flush()
    gmail = await add_mailbox(session, dev_user.id)
    outlook = await add_mailbox(session, dev_user.id, MailProvider.OUTLOOK, email="me@outlook.com")

    class Expired:
        async def search(self, *a, **kw):
            raise ReconnectRequired("token revoked")

        search_ids = search_ids_any = search

        async def get_thread(self, *a):
            raise ReconnectRequired("token revoked")

    opened = []

    def factory(ref):
        opened.append(ref)
        return Expired()

    sync = await runs.enqueue(session, outlook_ws.id, RunKind.SYNC)
    await runs.claim_next(session)
    await execute_run(
        sync.id, llm=ScriptedLLM([]), mailbox_factory=factory, session_factory=session_factory
    )
    await session.refresh(sync)
    assert [(r.id, r.provider) for r in opened] == [(outlook.id, MailProvider.OUTLOOK)]
    assert sync.status == RunStatus.FAILED
    assert sync.error == "reconnect_required: Outlook access expired. Reconnect Outlook."
    assert (await session.get(MailConnection, outlook.id)).needs_reconnect is True
    assert (await session.get(MailConnection, gmail.id)).needs_reconnect is False


async def test_a_disconnected_mailbox_fails_the_run_without_reading(
    session, session_factory, dev_user
):
    from app.models import MailProvider
    from app.models.workspace import WorkspaceStatus
    from app.services import connections

    ws = Workspace(
        user_id=dev_user.id,
        name="w",
        prompt="w",
        status=WorkspaceStatus.READY,
        mail_provider=MailProvider.OUTLOOK,
    )
    session.add(ws)
    await session.flush()
    conn = await add_mailbox(session, dev_user.id, MailProvider.OUTLOOK)
    conn_id = conn.id
    await connections.disconnect(session, dev_user.id, conn_id)
    sync = await runs.enqueue(session, ws.id, RunKind.SYNC)
    await runs.claim_next(session)
    await execute_run(
        sync.id,
        llm=ScriptedLLM([]),
        mailbox_factory=lambda _ref: object(),
        session_factory=session_factory,
    )
    await session.refresh(sync)
    assert sync.error == "mail_not_connected: Outlook is disconnected. Connect Outlook."
