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

MailProviderId = Literal["gmail", "outlook", "imap"]
ImapSecurity = Literal["ssl", "starttls"]  # TLS from the start (993) or STARTTLS (143)
MailAddress = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=3, max_length=320, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$"
    ),
]


class AccessInfo(BaseModel):
    """Why the user may (or may not) use Demux (app/services/access.py)."""

    status: Literal["admin", "subscription", "grant", "trial", "none"]
    ends_at: datetime | None = None  # trial end or free-access expiry
    subscribe_url: str | None = None  # "trial" / "none": where to subscribe


class ImapServerRead(BaseModel):
    host: str
    port: int
    security: ImapSecurity
    username: str


class MailboxRead(BaseModel):
    """A mail connection: the Gmail, Outlook or IMAP one workspace reads."""

    id: uuid.UUID
    provider: MailProviderId
    email: str  # the mailbox address, may differ from the login email
    # None: connected on the create page, waiting for the user's next workspace.
    workspace_id: uuid.UUID | None
    workspace_name: str | None
    connected: bool  # False once the user disconnected it (syncing paused)
    needs_reconnect: bool  # the provider rejected the tokens (or password): sign in again
    created_at: datetime
    imap: ImapServerRead | None = None  # IMAP only: its server (reconnecting asks the password)


def mailbox_read(conn: MailConnection, workspace_name: str | None = None) -> MailboxRead:
    imap = None
    if conn.provider.value == "imap" and conn.imap_host:
        imap = ImapServerRead(
            host=conn.imap_host,
            port=conn.imap_port or 993,
            security="starttls" if conn.imap_security == "starttls" else "ssl",
            username=conn.imap_username or conn.email,
        )
    return MailboxRead(
        id=conn.id,
        provider=conn.provider.value,
        email=conn.email,
        workspace_id=conn.workspace_id,
        workspace_name=workspace_name,
        connected=bool(conn.refresh_token_enc),
        needs_reconnect=conn.needs_reconnect,
        created_at=conn.created_at,
        imap=imap,
    )


class ImapLookup(BaseModel):
    email: MailAddress


class ImapSettingsRead(BaseModel):
    """What the IMAP form starts with for an address (app/mail/imap_presets.py)."""

    server: ImapServerRead | None  # None: this provider has no IMAP Demux can use
    provider_name: str | None  # e.g. "Yahoo Mail"; None for an unknown domain
    # password: the account password; app_password: one generated for Demux; oauth: use
    # the provider's own button; unsupported: no IMAP.
    login: Literal["password", "app_password", "oauth", "unsupported"]
    note: str | None
    help_url: str | None  # where to create an app password
    oauth: MailProviderId | None  # a provider button on this server that reads this inbox
    verified: bool  # found by a lookup (False: only a guess, the user should check it)
    # Which lookup answered: a known provider, MX records, the provider's autoconfig,
    # Mozilla's ISPDB, SRV records, a TLS probe, or a plain guess.
    source: Literal["preset", "mx", "autoconfig", "ispdb", "srv", "probe", "guess"]


class ImapConnect(BaseModel):
    """Sign in to an IMAP inbox: for the next workspace, or to reconnect `workspace_id`."""

    email: MailAddress  # the inbox address (also `from:me`)
    password: Annotated[str, StringConstraints(min_length=1, max_length=1024)]
    host: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=253)]
    port: Annotated[int, Field(ge=1, le=65535)] = 993
    security: ImapSecurity = "ssl"
    # The login name, when it is not the address (some hosts use a plain username).
    username: Annotated[str, StringConstraints(strip_whitespace=True, max_length=320)] = ""
    workspace_id: uuid.UUID | None = None


class Me(BaseModel):
    email: str  # login email (better-auth)
    name: str
    first_name: str  # asked at sign-up; "" for accounts created before that
    last_name: str
    # Every mailbox the user connected: one per workspace, plus (workspace_id None) the
    # one waiting for their next workspace. Each workspace reads only its own.
    mailboxes: list[MailboxRead]
    mail_providers: list[MailProviderId]  # the ones this server can connect
    # Dev only: a workspace created without a mailbox reads the sample (fake) mailbox.
    sample_mailbox: bool = False
    is_admin: bool = False  # may open /admin
    access: AccessInfo  # "none": the app answers 402 and shows the subscribe screen


PersonName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class MeUpdate(BaseModel):
    first_name: PersonName
    last_name: PersonName


class WorkspaceCreate(BaseModel):
    prompt: str = Field(min_length=3, max_length=4000)
    name: str | None = Field(default=None, max_length=200)
    # The mailbox it reads (one not used by a workspace yet). Default: the one waiting
    # for the user's next workspace.
    mailbox_id: uuid.UUID | None = None


class WorkspaceRename(BaseModel):
    name: str = Field(min_length=1, max_length=200)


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
    mailbox: MailboxRead | None = None  # None: no mailbox (dev sample mailbox)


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
    text: str = Field(min_length=1, max_length=4000)


class RunCreated(BaseModel):
    run_id: uuid.UUID
