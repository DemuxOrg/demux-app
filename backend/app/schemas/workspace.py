"""Pydantic schemas for the workspaces, runs and auth APIs.

Request/response shapes at the API boundary only (models and services never depend on
these). They also define the OpenAPI schema from which the frontend types are generated
(`make gen-api`).
"""

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.agent.palettes import PaletteId
from app.models.connection import MailConnection
from app.models.run import RunKind, RunStatus
from app.models.workspace import WorkspaceStatus

MailProviderId = Literal["gmail", "outlook"]


class AccessInfo(BaseModel):
    """Why the user may (or may not) use Demux (app/services/access.py)."""

    status: Literal["admin", "subscription", "grant", "trial", "none"]
    ends_at: datetime | None = None  # trial end or free-access expiry
    subscribe_url: str | None = None  # "trial" / "none": where to subscribe


class MailboxRead(BaseModel):
    """A connected inbox, the user's Gmail or Outlook (at most one of each)."""

    id: uuid.UUID
    provider: MailProviderId
    email: str  # the mailbox address, may differ from the login email
    workspace_names: list[str]  # the user's workspaces reading it, oldest first
    needs_reconnect: bool  # the provider rejected the tokens: sign in again
    created_at: datetime


def mailbox_read(conn: MailConnection, workspace_names: list[str] | None = None) -> MailboxRead:
    return MailboxRead(
        id=conn.id,
        provider=conn.provider.value,
        email=conn.email,
        workspace_names=workspace_names or [],
        needs_reconnect=conn.needs_reconnect or not conn.refresh_token_enc,
        created_at=conn.created_at,
    )


class NewWorkspaces(BaseModel):
    """The monthly allowance of new workspaces (app/services/workspaces.py)."""

    limit: int
    used: int  # created this calendar month (UTC), deleted ones included
    remaining: int
    resets_at: datetime  # when `used` starts over: the 1st of next month, 00:00 UTC


class Me(BaseModel):
    email: str  # login email (better-auth)
    name: str
    first_name: str  # asked at sign-up; "" for accounts created before that
    last_name: str
    # The inboxes the user connected, Gmail first: none, one or both. Each workspace
    # reads one of them; with both, creating a workspace must choose (`mail_provider`).
    mailboxes: list[MailboxRead]
    mail_providers: list[MailProviderId]  # the ones this server can connect
    # Dev only: a workspace created without an inbox reads the sample (fake) mailbox.
    sample_mailbox: bool = False
    is_admin: bool = False  # may open /admin
    new_workspaces: NewWorkspaces  # 0 remaining: creating a workspace is refused
    access: AccessInfo  # "none": the app answers 402 and shows the subscribe screen


PersonName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class MeUpdate(BaseModel):
    first_name: PersonName
    last_name: PersonName


# Whitespace is stripped before the length checks, so a blank value is a 422 instead of
# an empty prompt, name or message once the services strip it.
Prompt = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=4000)]
WorkspaceName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)
]
MessageText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)
]


class WorkspaceCreate(BaseModel):
    prompt: Prompt
    name: str | None = Field(default=None, max_length=200)
    # Which of the user's connected inboxes it reads. Optional while only one is
    # connected; required with both (409 `choose_inbox`).
    mail_provider: MailProviderId | None = None


class WorkspaceRename(BaseModel):
    name: WorkspaceName


class WorkspaceSummary(BaseModel):
    id: uuid.UUID
    short_id: str  # the id in its URL: /workspaces/<name>-<short_id>
    name: str
    prompt: str
    status: WorkspaceStatus
    last_synced_at: datetime | None
    record_counts: dict[str, int]
    created_at: datetime


class RunEvent(BaseModel):
    t: float
    phase: str
    tool: str | None = None
    label: str
    # Structured progress (reading emails): threads read so far and in total.
    done: int | None = None
    total: int | None = None


class SetupQuestion(BaseModel):
    id: str
    question: str
    options: list[str]
    recommended: int


class SetupState(BaseModel):
    """Where a build's clarifying questions stand (frontend/theme.md §7.10)."""

    questions_state: Literal["deciding", "asking", "answered", "timed_out", "none"]
    questions: list[SetupQuestion]
    answered: bool  # the user sent answers (the build may not have read them yet)
    answered_ids: list[str] = []  # questions answered so far (one moment each)
    # The look moment (§7.15): "asking" until answered or timed out; "from_prompt" when
    # the prompt says how it should look; "none" for builds from before the moment.
    look_state: Literal["asking", "answered", "timed_out", "from_prompt", "none"] = "none"
    look_from_prompt: bool = False


Answer = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]


class SetupUpdate(BaseModel):
    """One question moment's answer (§7.15): clarifying answers by question id (merged
    into those already given), and/or how the workspace should look."""

    answers: dict[str, Answer] | None = Field(default=None, min_length=1, max_length=5)
    look: Answer | None = None

    @model_validator(mode="after")
    def _something(self) -> "SetupUpdate":
        if not self.answers and self.look is None:
            raise ValueError("Send answers or a look.")
        return self


class ActiveRun(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: RunKind
    status: RunStatus
    events: list[RunEvent]
    created_at: datetime
    setup: SetupState | None = None  # build runs only


class WorkspaceDetail(BaseModel):
    id: uuid.UUID
    short_id: str
    name: str
    prompt: str
    status: WorkspaceStatus
    data_version: int
    app_version: int
    last_synced_at: datetime | None
    record_counts: dict[str, int]
    queries: list[str]
    palette: PaletteId
    active_run: ActiveRun | None
    last_error: str | None
    can_undo: bool
    created_at: datetime
    mail_provider: MailProviderId | None = None  # None: the dev sample mailbox
    # The user's connection for `mail_provider`; None while it isn't connected.
    mailbox: MailboxRead | None = None


class WorkspacePulse(BaseModel):
    """Polled every few seconds by an open workspace page: when any of these change, the
    page reloads the workspace (and its data or app if their version moved)."""

    status: WorkspaceStatus
    data_version: int
    app_version: int
    last_synced_at: datetime | None
    active_run_id: uuid.UUID | None


class AppDoc(BaseModel):
    html: str | None
    version: int
    # v3: a studio app designed by the UI model; v2: a kit app; v1: plain HTML + JS.
    # The shell for each is GET /app-shell?runtime=…
    runtime: Literal["v1", "v2", "v3"]
    # True while the workspace has no app yet: the preview (one list per record type)
    # is served so the build can show records filling in (theme.md §7.10).
    provisional: bool = False


class PaletteInfo(BaseModel):
    """What the frontend needs to draw a palette tile (frontend/theme.md §7.10)."""

    id: PaletteId
    name: str
    accent: str
    accent_ink: str
    accent_soft: str
    series: list[str]  # series 1-5, hex


class AppShell(BaseModel):
    head: str
    palettes: list[PaletteInfo]


class DataDoc(BaseModel):
    data: dict[str, Any]
    version: int


class GuideDoc(BaseModel):
    guide: str
    queries: list[str]


class ChangeRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    run_id: uuid.UUID | None
    record_type: str
    record_id: str
    op: str
    before: dict[str, Any] | None
    after: dict[str, Any] | None
    thread_ids: list[str]
    created_at: datetime


class RunRead(BaseModel):
    id: uuid.UUID
    kind: RunKind
    status: RunStatus
    input_text: str | None
    summary: str | None
    error: str | None
    cost_usd: float
    input_tokens: int
    output_tokens: int
    events: list[RunEvent]
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    duration_s: float | None


class MessageCreate(BaseModel):
    text: MessageText


class RunCreated(BaseModel):
    run_id: uuid.UUID
