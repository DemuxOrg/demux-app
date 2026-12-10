"""Worker process: executes queued runs and schedules syncs (`make worker`).

- Claims queued runs from Postgres (`FOR UPDATE SKIP LOCKED`), at most one run per
  workspace at a time, up to WORKER_CONCURRENCY runs in parallel.
- Watches every inbox a `ready` workspace reads for new mail (every MAIL_WATCH_SECONDS,
  one small request per inbox, `app/services/mail_watch.py`) and queues a sync the moment
  mail arrives; the claim loop wakes at once to run it.
- Every SYNC_INTERVAL_MIN, enqueues a sync for each `ready` workspace with no active run
  (skipping workspaces whose mailbox is disconnected or must be reconnected): the safety
  net for mail the watch missed.
- Each run reads the inbox its workspace reads, the user's Gmail or Outlook
  (app/services/connections.py).
- About once an hour, refreshes the mail grants not used for a day, so they never lapse
  and a dead one shows "Reconnect" at once (`app/auth/tokens.py: keep_alive`), then
  counts each user's received messages per finished day (message ids only, never
  content) into `mailbox_daily_stats` for the admin pages.
- Runs queued demo-inbox seeds from /admin (`app/services/demo.py`).
- Stops a running run whose row is gone (its workspace was deleted, e.g. a cancelled
  build), checked every tick, so it stops spending.
- Runs queued evals from /admin/evals, one at a time, each in its own process
  (`app/services/evals.py`).
- Logs ids, counts and costs only.
"""

import asyncio
import logging
import signal
import uuid
from datetime import UTC, datetime

from sqlalchemy import select, update

from app.agent import flows
from app.agent.context import BudgetExceeded, RunContext, WorkspaceState
from app.agent.llm import ChatModel, LLMError, MeteredLLM, OpenAICompatibleLLM, usage_scope
from app.agent.loop import PhaseFailed
from app.auth import tokens
from app.core.config import settings
from app.core.logging import setup_logging
from app.db.session import SessionLocal
from app.mail.base import Mailbox, MailboxError, ReconnectRequired
from app.models.connection import MailConnection
from app.models.run import Run, RunKind, RunStatus
from app.models.workspace import Workspace, WorkspaceStatus
from app.services import connections, demo, evals, mail_watch, mailbox_stats, runs
from app.services.connections import ConnectionRef

logger = logging.getLogger("app.worker")


def mailbox_for(ref: ConnectionRef | None) -> Mailbox:
    """The workspace's mailbox; None (no connection) is the dev sample mailbox."""
    return connections.open_mailbox(ref, SessionLocal)


async def execute_run(
    run_id: uuid.UUID,
    *,
    llm: ChatModel | None = None,
    mailbox_factory=mailbox_for,
    session_factory=SessionLocal,
    now: datetime | None = None,
) -> None:
    """Execute one claimed (running) run end to end and record its outcome."""
    async with session_factory() as s:
        run = await s.get(Run, run_id)
        assert run is not None
        ws = await s.get(Workspace, run.workspace_id)
        assert ws is not None
        kind, payload, user_id, ws_id = run.kind, dict(run.input), ws.user_id, ws.id
        provider = ws.mail_provider
        conn = await connections.for_workspace(s, ws)
        # Plain values: the session commits below, which expires the row.
        ref = ConnectionRef(conn.id, conn.provider) if conn else None
        label = provider.label if provider else "Mail"
        unreadable = not connections.usable(conn) and not (
            provider is None and connections.sample_mailbox()
        )
        if kind == RunKind.BUILD:
            ws.status = WorkspaceStatus.BUILDING
            ws.last_error = None
            await s.commit()
        state = WorkspaceState(
            prompt=ws.prompt,
            name=ws.name,
            data=dict(ws.data or {}),
            guide=ws.guide,
            config=dict(ws.config or {}),
            app_html=ws.app_html,
            data_version=ws.data_version,
            app_version=ws.app_version,
            last_synced_at=ws.last_synced_at,
            palette=ws.palette,
        )
        recent = await runs.recent_summaries(s, ws_id) if kind == RunKind.EDIT else []

    persister = runs.DbPersister(session_factory, ws_id, run_id, user_id)
    mailbox = mailbox_factory(ref)
    ctx = RunContext(
        state=state,
        mailbox=mailbox,
        persister=persister,
        run_id=str(run_id),
        now=now or datetime.now(UTC),
        lookback_days=settings.LOOKBACK_DAYS,
        max_build_threads=settings.BUILD_MAX_THREADS,
        inline_max_chars=settings.DATA_INLINE_MAX_CHARS,
        setup_wait=float(settings.SETUP_WAIT_SECONDS) if kind == RunKind.BUILD else 0.0,
    )
    cfg = flows.FlowConfig.from_settings(MeteredLLM(llm or OpenAICompatibleLLM()))
    status, summary, error, ws_status = RunStatus.DONE, None, None, None
    with usage_scope(
        session_factory=session_factory, user_id=user_id, workspace_id=ws_id, run_id=run_id
    ):
        try:
            if unreadable:
                raise ReconnectRequired("mailbox disconnected or expired")
            if kind == RunKind.BUILD:
                summary = await flows.build(ctx, cfg)
                ws_status = WorkspaceStatus.READY
            elif kind == RunKind.SYNC:
                summary = await flows.sync(ctx, cfg)
            else:
                summary = await flows.edit(ctx, cfg, str(payload.get("text", "")), recent)
        except flows.CannotBuild as e:
            status, error, ws_status = RunStatus.FAILED, str(e), WorkspaceStatus.FAILED
        except ReconnectRequired:
            if provider is None:
                error = "mail_not_connected: This workspace has no inbox. Connect one."
            elif ref is None:
                error = f"mail_not_connected: {label} is disconnected. Connect {label}."
            else:
                error = f"reconnect_required: {label} access expired. Reconnect {label}."
                async with session_factory() as s:
                    await s.execute(
                        update(MailConnection)
                        .where(MailConnection.id == ref.id)
                        .values(needs_reconnect=True)
                    )
                    await s.commit()
            status = RunStatus.FAILED
        except BudgetExceeded as e:
            status, error = RunStatus.FAILED, f"budget_exceeded: {e}"
        except LLMError as e:
            status, error = RunStatus.FAILED, f"llm_error: {e}"
        except PhaseFailed:
            status, error = (
                RunStatus.FAILED,
                "agent_stuck: The agent could not finish this step. Try again, or rephrase.",
            )
        except MailboxError as e:
            status, error = RunStatus.FAILED, f"mail_error: {label} could not be read: {e}."
        except Exception as e:  # noqa: BLE001 - the worker must survive any run
            logger.exception("run %s crashed", run_id)
            status, error = RunStatus.FAILED, f"internal_error: {type(e).__name__}"
        finally:
            aclose = getattr(mailbox, "aclose", None)
            if aclose:
                await aclose()

    if status == RunStatus.FAILED and kind == RunKind.BUILD:
        ws_status = WorkspaceStatus.FAILED

    async with session_factory() as s:
        run = await s.get(Run, run_id)
        if run is None:  # the workspace was deleted meanwhile (a cancelled build)
            logger.info("run %s was deleted before it finished", run_id)
            return
        run.status = status
        run.summary = summary
        run.error = error
        run.finished_at = datetime.now(UTC)
        values: dict = {}
        if ws_status is not None:
            values["status"] = ws_status
        if kind == RunKind.BUILD:
            values["last_error"] = error
        if values:
            await s.execute(update(Workspace).where(Workspace.id == ws_id).values(**values))
        if kind == RunKind.SYNC and summary == runs.NO_NEW_EMAILS:
            await runs.prune_empty_syncs(s, ws_id, keep=run_id)
        await s.commit()
    logger.info(
        "run %s kind=%s status=%s cost=%.4f", run_id, kind.value, status.value, persister.cost
    )


async def count_mailboxes(mailbox_factory=mailbox_for, session_factory=SessionLocal) -> int:
    """Store missing per-day received-message counts. Returns how many days were stored.

    A user's count is the sum over their distinct mailboxes (two workspaces reading the
    same account count it once). If one mailbox fails, that user's days wait for the
    next hour, so a day is never stored half counted."""
    async with session_factory() as s:
        due = await mailbox_stats.missing_days(s)
    stored = 0
    for user_id, refs, days in due:
        boxes = [mailbox_factory(ref) for ref in refs]
        try:
            for day in days:
                start, end = mailbox_stats.day_bounds(day)
                count = 0
                for box in boxes:
                    count += await box.count_received(start, end)
                async with session_factory() as s:
                    await mailbox_stats.save_count(s, user_id, day, count)
                    await s.commit()
                stored += 1
        except MailboxError as e:  # includes ReconnectRequired: try again next hour
            logger.warning("mailbox count failed user=%s (%s)", user_id, type(e).__name__)
        finally:
            for box in boxes:
                aclose = getattr(box, "aclose", None)
                if aclose:
                    await aclose()
    return stored


class Worker:
    def __init__(self) -> None:
        self.tasks: set[asyncio.Task] = set()
        self.running: dict[uuid.UUID, asyncio.Task] = {}  # run id → its task
        self.stopping = asyncio.Event()
        self.wake = asyncio.Event()  # set by the mail watch when it queues a sync
        self.watcher: asyncio.Task | None = None
        self.last_schedule = 0.0
        self.last_mail_count = -3600.0
        self.counting: asyncio.Task | None = None
        self.eval_task: asyncio.Task | None = None

    def start_mailbox_count(self) -> None:
        """Hourly, in the background, so a large inbox never delays claiming runs. First
        the mail keep-alive (app/auth/tokens.py), which refreshes the connections idle for
        a day."""
        if self.counting is not None and not self.counting.done():
            return

        async def run() -> None:
            try:
                # Keep idle mail grants alive, and spot dead ones before a build needs them.
                refreshed, expired = await tokens.keep_alive(SessionLocal)
                if refreshed or expired:
                    logger.info("mail keep-alive: refreshed=%s expired=%s", refreshed, expired)
            except Exception:  # noqa: BLE001
                logger.exception("mail keep-alive failed")
            try:
                n = await count_mailboxes()
                if n:
                    logger.info("stored %s mailbox day counts", n)
            except Exception:  # noqa: BLE001
                logger.exception("mailbox count failed")

        self.counting = asyncio.create_task(run())

    async def watch_mail(self, watch: "mail_watch.MailWatch | None" = None) -> None:
        """The new-mail watch, in the background so a slow inbox never delays claiming
        runs. Wakes the claim loop when it queues a sync."""
        watch = watch or mail_watch.MailWatch()
        loop = asyncio.get_running_loop()
        try:
            while not self.stopping.is_set():
                started = loop.time()
                try:
                    if await watch.tick():
                        self.wake.set()
                except Exception:  # noqa: BLE001
                    logger.exception("mail watch tick failed")
                pause = max(0.5, settings.MAIL_WATCH_SECONDS - (loop.time() - started))
                try:
                    await asyncio.wait_for(self.stopping.wait(), timeout=pause)
                except TimeoutError:
                    pass
        finally:
            await watch.aclose()

    async def nap(self, seconds: float) -> None:
        """Wait `seconds` for the next tick, less when stopping or when the mail watch
        queued a sync (so it is claimed at once)."""
        waits = [asyncio.create_task(self.stopping.wait()), asyncio.create_task(self.wake.wait())]
        try:
            await asyncio.wait(waits, timeout=seconds, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for w in waits:
                w.cancel()
            await asyncio.gather(*waits, return_exceptions=True)
        self.wake.clear()

    async def schedule_syncs(self) -> None:
        async with SessionLocal() as s:
            due = await runs.workspaces_due_for_sync(s, settings.SYNC_INTERVAL_MIN)
            for ws_id in due:
                await runs.enqueue(s, ws_id, RunKind.SYNC, conflict_if_active=False)
            await s.commit()
        if due:
            logger.info("scheduled %s syncs", len(due))

    async def claim_seed(self) -> None:
        """Start the next queued demo-inbox seed (/admin), if any."""
        async with SessionLocal() as s:
            seed = await demo.claim_next(s)
            await s.commit()
        if seed is not None:
            logger.info("claimed demo seed %s", seed.id)
            task = asyncio.create_task(demo.execute_seed(seed.id, session_factory=SessionLocal))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)

    async def claim_eval(self) -> None:
        """Start the next queued eval (/admin/evals) unless one is running."""
        if self.eval_task is not None and not self.eval_task.done():
            return
        async with SessionLocal() as s:
            run = await evals.claim_next(s)
            await s.commit()
        if run is not None:
            logger.info("claimed eval %s", run.id)
            self.eval_task = asyncio.create_task(evals.spawn(run.id, session_factory=SessionLocal))

    async def stop_deleted_runs(self, session_factory=SessionLocal) -> int:
        """Stop runs whose row is gone: their workspace was deleted (the user cancelled a
        build, or deleted a workspace mid-run), so finishing would only spend money on a
        workspace nobody can see. Checked every tick (2 s). Returns how many stopped."""
        live = [r for r, t in self.running.items() if not t.done()]
        if not live:
            return 0
        async with session_factory() as s:
            kept = set(await s.scalars(select(Run.id).where(Run.id.in_(live))))
        stopped = 0
        for run_id in live:
            if run_id not in kept:
                logger.info("run %s was deleted, stopping it", run_id)
                self.running[run_id].cancel()
                stopped += 1
        return stopped

    async def claim(self) -> uuid.UUID | None:
        async with SessionLocal() as s:
            run = await runs.claim_next(s)
            await s.commit()
            return run.id if run else None

    async def loop(self) -> None:
        async with SessionLocal() as s:
            n = await runs.fail_stale_running(s)
            await demo.fail_stale(s)
            await evals.fail_stale(s)
            await s.commit()
        if n:
            logger.info("marked %s interrupted runs as failed", n)
        logger.info(
            "worker started: concurrency=%s sync_interval=%smin mail_watch=%ss",
            settings.WORKER_CONCURRENCY,
            settings.SYNC_INTERVAL_MIN,
            settings.MAIL_WATCH_SECONDS,
        )
        if settings.MAIL_WATCH_SECONDS > 0:
            self.watcher = asyncio.create_task(self.watch_mail())
        loop = asyncio.get_running_loop()
        while not self.stopping.is_set():
            try:
                if loop.time() - self.last_schedule >= 60:
                    self.last_schedule = loop.time()
                    await self.schedule_syncs()
                if loop.time() - self.last_mail_count >= 3600:
                    self.last_mail_count = loop.time()
                    self.start_mailbox_count()
                await self.claim_seed()
                await self.claim_eval()
                while len(self.tasks) < settings.WORKER_CONCURRENCY:
                    run_id = await self.claim()
                    if run_id is None:
                        break
                    logger.info("claimed run %s", run_id)
                    task = asyncio.create_task(execute_run(run_id))
                    self.tasks.add(task)
                    self.running[run_id] = task
                    task.add_done_callback(self.tasks.discard)
                    task.add_done_callback(lambda _t, r=run_id: self.running.pop(r, None))
                await self.stop_deleted_runs()
            except Exception:  # noqa: BLE001
                logger.exception("worker tick failed")
            await self.nap(2)
        if self.watcher is not None:
            await asyncio.gather(self.watcher, return_exceptions=True)
        if self.eval_task is not None and not self.eval_task.done():
            self.eval_task.cancel()  # stops the eval process; marked failed on restart
            await asyncio.gather(self.eval_task, return_exceptions=True)
        if self.tasks:
            logger.info("waiting for %s running runs", len(self.tasks))
            await asyncio.gather(*self.tasks, return_exceptions=True)


async def main() -> None:
    setup_logging(settings.ENV, settings.LOG_LEVEL)
    worker = Worker()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, worker.stopping.set)
    await worker.loop()


if __name__ == "__main__":
    asyncio.run(main())
