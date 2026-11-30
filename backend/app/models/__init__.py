"""Model registry.

Importing this package registers every model on `Base.metadata`, which Alembic needs
for autogenerate. Add new models here.
"""

from app.models.access import AccessGrant, BillingCustomer
from app.models.admin import AdminAudit, DemoSeed, DemoSeedStatus
from app.models.auth import AuthAccount, AuthSession, AuthVerification
from app.models.connection import MailConnection, MailProvider
from app.models.eval import EvalRun, EvalRunStatus
from app.models.run import Change, ProcessedMessage, Run, RunKind, RunStatus, Snapshot
from app.models.usage import LLMCall, MailboxDailyStat
from app.models.user import User
from app.models.workspace import (
    Workspace,
    WorkspaceAllowanceGrant,
    WorkspaceCreation,
    WorkspaceStatus,
)

__all__ = [
    "AccessGrant",
    "AdminAudit",
    "BillingCustomer",
    "DemoSeed",
    "DemoSeedStatus",
    "EvalRun",
    "EvalRunStatus",
    "LLMCall",
    "MailConnection",
    "MailProvider",
    "MailboxDailyStat",
    "AuthAccount",
    "AuthSession",
    "AuthVerification",
    "Change",
    "ProcessedMessage",
    "Run",
    "RunKind",
    "RunStatus",
    "Snapshot",
    "User",
    "Workspace",
    "WorkspaceAllowanceGrant",
    "WorkspaceCreation",
    "WorkspaceStatus",
]
