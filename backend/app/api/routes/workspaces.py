"""`/api/v1/workspaces` endpoints (build spec §8).

A workspace reads one of the user's connected inboxes (`mail_provider`, and `mailbox`
in the detail): creating one takes `mail_provider`, required when both Gmail and
Outlook are connected.

`GET /{id}/email?thread=…` is the one that answers with a redirect: "Open email" in an
app opens it in a new tab, and it sends the browser to that email in the workspace's
inbox (app/services/email_links.py).

Each handler parses input, calls a service with the current user's id, and returns a
schema. `{workspace_id}` is the UUID or the `short_id` in the workspace's URL. Unknown
or foreign ids are 404. Users without access (no subscription, trial or
free access) get 402 `subscription_required` from every `/workspaces` route.
"""

import functools
import hashlib
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request, Response, status
from fastapi.responses import RedirectResponse
from sqlalchemy import exists, select

from app.agent.default_app import DEFAULT_APP
from app.agent.palettes import PALETTES, valid_palette
from app.agent.shell import app_runtime, shell_head
from app.api.deps import CurrentUser, SessionDep, WorkspaceId, get_entitled_user
from app.core.config import settings
from app.models.connection import MailProvider
from app.models.run import Change, Run, RunKind
from app.models.workspace import Workspace
from app.schemas.workspace import (
    ActiveRun,
    AppDoc,
    AppShell,
    ChangeRead,
    DataDoc,
    GuideDoc,
    MessageCreate,
    PaletteInfo,
    RunCreated,
    RunRead,
    SetupState,
    SetupUpdate,
    WorkspaceCreate,
    WorkspaceDetail,
    WorkspacePulse,
    WorkspaceRename,
    WorkspaceSummary,
    mailbox_read,
)
from app.services import connections, email_links, store
from app.services import runs as runs_service
from app.services import setup as setup_service
from app.services import workspaces as service

# Only users with access (subscription, trial, free access, admin): 402 otherwise.
router = APIRouter(
    prefix="/workspaces", tags=["workspaces"], dependencies=[Depends(get_entitled_user)]
)
shell_router = APIRouter(tags=["workspaces"])


def _summary(w: Workspace) -> WorkspaceSummary:
    return WorkspaceSummary(
        id=w.id,
        short_id=w.short_id,
        name=w.name,
        prompt=w.prompt,
        status=w.status,
        last_synced_at=w.last_synced_at,
        record_counts=service.record_counts(w),
        created_at=w.created_at,
    )


def _run(r: Run) -> RunRead:
    duration = (
        (r.finished_at - r.started_at).total_seconds() if r.finished_at and r.started_at else None
    )
    return RunRead(
        id=r.id,
        kind=r.kind,
        status=r.status,
        input_text=r.input.get("text") if r.input else None,
        summary=r.summary,
        error=r.error,
        cost_usd=float(r.cost_usd or 0),
        input_tokens=r.input_tokens,
        output_tokens=r.output_tokens,
        events=r.events or [],
        created_at=r.created_at,
        started_at=r.started_at,
        finished_at=r.finished_at,
        duration_s=duration,
    )


def _active(r: Run) -> ActiveRun:
    setup = setup_service.setup_state(r)
    return ActiveRun(
        id=r.id,
        kind=r.kind,
        status=r.status,
        events=r.events or [],
        created_at=r.created_at,
        setup=SetupState(**setup) if setup else None,
    )


def _change(c: Change) -> ChangeRead:
    return ChangeRead(
        id=c.id,
        run_id=c.run_id,
        record_type=c.record_type,
        record_id=c.record_id,
        op=c.op,
        before=c.before,
        after=c.after,
        thread_ids=[],
        created_at=c.created_at,
    )


@functools.cache
def _shell_response(runtime: str) -> tuple[bytes, str]:
    """The shell's JSON body and its ETag, built once per runtime and process: it only
    changes with the code (`make kit` + a restart), and it is ~1.6 MB."""
    body = AppShell(
        head=shell_head(runtime),
        palettes=[
            PaletteInfo(
                id=p.id,
                name=p.name,
                accent=p.accent,
                accent_ink=p.ink,
                accent_soft=p.soft,
                series=p.series_hex,
            )
            for p in PALETTES.values()
        ],
    ).model_dump_json()
    return body.encode(), f'"{hashlib.sha256(body.encode()).hexdigest()[:32]}"'


@shell_router.get("/app-shell", response_model=AppShell)
async def app_shell(request: Request, runtime: Literal["v1", "v2", "v3"] = "v1") -> Response:
    """The fixed <head> content (CSP, fonts, bridge, and the runtime's libraries) every
    app iframe of that runtime is wrapped in, and the palettes v1 and v2 apps use.

    Cached by the browser and revalidated with its ETag on every use (`no-cache`): a
    repeat visit gets a 304 instead of the ~600 KB (gzipped) body."""
    body, etag = _shell_response(runtime)
    headers = {"ETag": etag, "Cache-Control": "public, no-cache"}
    if etag in request.headers.get("if-none-match", ""):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    return Response(body, media_type="application/json", headers=headers)


@router.get("", response_model=list[WorkspaceSummary])
async def list_workspaces(session: SessionDep, user: CurrentUser):
    return [_summary(w) for w in await service.list_workspaces(session, user.id)]


@router.post("", response_model=WorkspaceSummary, status_code=status.HTTP_201_CREATED)
async def create_workspace(body: WorkspaceCreate, session: SessionDep, user: CurrentUser):
    return _summary(
        await service.create_workspace(
            session,
            user.id,
            body.prompt,
            body.name,
            provider=MailProvider(body.mail_provider) if body.mail_provider else None,
        )
    )


@router.get("/{workspace_id}", response_model=WorkspaceDetail)
async def get_workspace(workspace_id: WorkspaceId, session: SessionDep, user: CurrentUser):
    w = await service.get_workspace(session, user.id, workspace_id)
    conn = await connections.for_workspace(session, w)
    active = await runs_service.active_run(session, w.id)
    has_snapshot = await session.scalar(
        select(exists(store.undoable_snapshots(w.id).subquery().select()))
    )
    return WorkspaceDetail(
        id=w.id,
        short_id=w.short_id,
        name=w.name,
        prompt=w.prompt,
        status=w.status,
        data_version=w.data_version,
        app_version=w.app_version,
        last_synced_at=w.last_synced_at,
        record_counts=service.record_counts(w),
        queries=list((w.config or {}).get("queries", [])),
        palette=valid_palette(w.palette),
        active_run=_active(active) if active else None,
        last_error=w.last_error,
        can_undo=bool(has_snapshot) and active is None,
        created_at=w.created_at,
        mail_provider=w.mail_provider.value if w.mail_provider else None,
        mailbox=mailbox_read(conn) if conn else None,
    )


@router.get("/{workspace_id}/pulse", response_model=WorkspacePulse)
async def get_pulse(workspace_id: WorkspaceId, session: SessionDep, user: CurrentUser):
    """A few scalars an open page polls every 3 s to notice a sync, new records or a new
    app within seconds, without loading the workspace's data or app."""
    p = await service.pulse(session, user.id, workspace_id)
    return WorkspacePulse(
        status=p.status,
        data_version=p.data_version,
        app_version=p.app_version,
        last_synced_at=p.last_synced_at,
        active_run_id=p.active_run_id,
    )


@router.patch("/{workspace_id}", response_model=WorkspaceSummary)
async def rename_workspace(
    workspace_id: WorkspaceId, body: WorkspaceRename, session: SessionDep, user: CurrentUser
):
    return _summary(await service.rename_workspace(session, user.id, workspace_id, body.name))


@router.post("/{workspace_id}/setup", response_model=ActiveRun)
async def update_setup(
    workspace_id: WorkspaceId, body: SetupUpdate, session: SessionDep, user: CurrentUser
):
    """One question moment's answer while the workspace is built (theme.md §7.15)."""
    run = await setup_service.update_setup(
        session, user.id, workspace_id, answers=body.answers, look=body.look
    )
    return _active(run)


@router.delete("/{workspace_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_workspace(workspace_id: WorkspaceId, session: SessionDep, user: CurrentUser):
    await service.delete_workspace(session, user.id, workspace_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{workspace_id}/app", response_model=AppDoc)
async def get_app(workspace_id: WorkspaceId, session: SessionDep, user: CurrentUser):
    w = await service.get_workspace(session, user.id, workspace_id)
    if w.app_html is None:  # no app yet: the preview the live build fills in (§7.10)
        return AppDoc(html=DEFAULT_APP, version=w.app_version, runtime="v3", provisional=True)
    return AppDoc(html=w.app_html, version=w.app_version, runtime=app_runtime(w.app_html))


@router.get("/{workspace_id}/data", response_model=DataDoc)
async def get_data(workspace_id: WorkspaceId, session: SessionDep, user: CurrentUser):
    w = await service.get_workspace(session, user.id, workspace_id)
    return DataDoc(data=w.data or {}, version=w.data_version)


@router.get("/{workspace_id}/email", response_class=RedirectResponse, status_code=302)
async def open_email(
    workspace_id: WorkspaceId,
    session: SessionDep,
    user: CurrentUser,
    thread: str = Query(min_length=1, max_length=email_links.MAX_THREAD_ID),
):
    """Redirects to a record's source email in the inbox the workspace reads (Gmail or
    Outlook). An inbox that can't be read sends the user back to the workspace, whose
    banner asks them to reconnect it."""
    w = await service.get_workspace(session, user.id, workspace_id)
    try:
        url = await email_links.email_url(session, w, thread)
    except email_links.InboxUnreadableError:
        url = f"{settings.FRONTEND_URL}/workspaces/{w.short_id}"
    return RedirectResponse(url, status_code=302)


@router.get("/{workspace_id}/guide", response_model=GuideDoc)
async def get_guide(workspace_id: WorkspaceId, session: SessionDep, user: CurrentUser):
    w = await service.get_workspace(session, user.id, workspace_id)
    return GuideDoc(guide=w.guide, queries=list((w.config or {}).get("queries", [])))


@router.get("/{workspace_id}/changes", response_model=list[ChangeRead])
async def list_changes(
    workspace_id: WorkspaceId,
    session: SessionDep,
    user: CurrentUser,
    limit: int = Query(50, ge=1, le=200),
    before: datetime | None = None,
):
    w = await service.get_workspace(session, user.id, workspace_id)
    changes = await runs_service.list_changes(session, w.id, limit, before)
    # Source thread ids come from the record's current _sources for the cited messages.
    out = []
    for c in changes:
        item = _change(c)
        rec = (w.data or {}).get(c.record_type, {}).get(c.record_id) or {}
        wanted = set(c.source_message_ids or [])
        tids = [s["thread_id"] for s in rec.get("_sources", []) if s["message_id"] in wanted]
        item.thread_ids = list(dict.fromkeys(tids))
        out.append(item)
    return out


@router.get("/{workspace_id}/runs", response_model=list[RunRead])
async def list_runs(
    workspace_id: WorkspaceId,
    session: SessionDep,
    user: CurrentUser,
    limit: int = Query(20, ge=1, le=100),
):
    w = await service.get_workspace(session, user.id, workspace_id)
    return [_run(r) for r in await runs_service.list_runs(session, w.id, limit)]


@router.post("/{workspace_id}/messages", response_model=RunCreated, status_code=202)
async def post_message(
    workspace_id: WorkspaceId, body: MessageCreate, session: SessionDep, user: CurrentUser
):
    w = await service.get_workspace(session, user.id, workspace_id)
    await service.require_mailbox(session, w, "first")
    run = await runs_service.enqueue(session, w.id, RunKind.EDIT, {"text": body.text.strip()})
    return RunCreated(run_id=run.id)


@router.post("/{workspace_id}/sync", response_model=RunCreated, status_code=202)
async def sync_now(workspace_id: WorkspaceId, session: SessionDep, user: CurrentUser):
    w = await service.get_workspace(session, user.id, workspace_id)
    await service.require_mailbox(session, w, "first")
    run = await runs_service.enqueue(session, w.id, RunKind.SYNC, conflict_if_active=False)
    return RunCreated(run_id=run.id)


@router.post("/{workspace_id}/undo", response_model=DataDoc)
async def undo(workspace_id: WorkspaceId, session: SessionDep, user: CurrentUser):
    w = await store.undo(session, user.id, workspace_id)
    return DataDoc(data=w.data or {}, version=w.data_version)


@router.post("/{workspace_id}/rebuild", response_model=WorkspaceSummary)
async def rebuild(workspace_id: WorkspaceId, session: SessionDep, user: CurrentUser):
    return _summary(await service.rebuild_workspace(session, user.id, workspace_id))
