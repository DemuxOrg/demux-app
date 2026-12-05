"""encrypt user data at rest (AES-256-GCM, a key per workspace / per user)

Every column holding what a user typed or what the agent took from their emails moves
to an encrypted `<name>_enc` bytea column (app/core/crypto.py, docs/DATA_SECURITY.md):

- workspaces: name, prompt, config, guide, app_html, data, last_error
- runs: input, events, summary, error
- changes: record_type, record_id, before, after
- snapshots: data, guide, app_html, config
- mail_connections: email; the OAuth tokens move from Fernet (TOKEN_ENCRYPTION_KEY) to the
  same AES-256-GCM scheme with the user's key.

Two clear columns replace SQL that read the plaintext: `workspaces.record_count` (/admin)
and `runs.no_new_emails` (pruning empty syncs).

Needs DATA_ENCRYPTION_KEY when there are rows to encrypt, and TOKEN_ENCRYPTION_KEY when
mail tokens exist. The old plaintext stays in the table files until Postgres rewrites
them: run `VACUUM FULL` on these tables afterwards (docs/DATA_SECURITY.md, "Migrating").

Downgrade decrypts everything back (and re-encrypts tokens with TOKEN_ENCRYPTION_KEY).

Revision ID: 5c1e9a7d2b40
Revises: b4aa52e347f9
Create Date: 2026-12-05 12:00:00.000000
"""

import json
from collections.abc import Iterator, Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "5c1e9a7d2b40"
down_revision: str | None = "b4aa52e347f9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BATCH = 200

# table -> (owner kind, owner column, [(column, kind, required)])
# Labels are "<table>.<column>", as in the models' SealedField definitions.
TABLES: dict[str, tuple[str, str, list[tuple[str, str, bool]]]] = {
    "workspaces": (
        "workspace",
        "id",
        [
            ("name", "text", True),
            ("prompt", "text", True),
            ("config", "json", False),
            ("guide", "text", False),
            ("app_html", "text", False),
            ("data", "json", False),
            ("last_error", "text", False),
        ],
    ),
    "runs": (
        "workspace",
        "workspace_id",
        [
            ("input", "json", False),
            ("events", "json", False),
            ("summary", "text", False),
            ("error", "text", False),
        ],
    ),
    "changes": (
        "workspace",
        "workspace_id",
        [
            ("record_type", "text", True),
            ("record_id", "text", True),
            ("before", "json", False),
            ("after", "json", False),
        ],
    ),
    "snapshots": (
        "workspace",
        "workspace_id",
        [
            ("data", "json", False),
            ("guide", "text", False),
            ("app_html", "text", False),
            ("config", "json", False),
        ],
    ),
    "mail_connections": ("user", "user_id", [("email", "text", True)]),
}

# The plaintext columns as they were (for the downgrade): (type, nullable, server default).
OLD: dict[tuple[str, str], tuple[Any, bool, str | None]] = {
    ("workspaces", "name"): (sa.Text(), False, None),
    ("workspaces", "prompt"): (sa.Text(), False, None),
    ("workspaces", "config"): (postgresql.JSONB(), False, "'{}'::jsonb"),
    ("workspaces", "guide"): (sa.Text(), False, "''"),
    ("workspaces", "app_html"): (sa.Text(), True, None),
    ("workspaces", "data"): (postgresql.JSONB(), False, "'{}'::jsonb"),
    ("workspaces", "last_error"): (sa.Text(), True, None),
    ("runs", "input"): (postgresql.JSONB(), False, "'{}'::jsonb"),
    ("runs", "events"): (postgresql.JSONB(), False, "'[]'::jsonb"),
    ("runs", "summary"): (sa.Text(), True, None),
    ("runs", "error"): (sa.Text(), True, None),
    ("changes", "record_type"): (sa.Text(), False, None),
    ("changes", "record_id"): (sa.Text(), False, None),
    ("changes", "before"): (postgresql.JSONB(), True, None),
    ("changes", "after"): (postgresql.JSONB(), True, None),
    ("snapshots", "data"): (postgresql.JSONB(), False, None),
    ("snapshots", "guide"): (sa.Text(), False, None),
    ("snapshots", "app_html"): (sa.Text(), True, None),
    ("snapshots", "config"): (postgresql.JSONB(), False, None),
    ("mail_connections", "email"): (sa.Text(), False, None),
}
# What a NOT NULL plaintext column gets back from an encrypted NULL.
EMPTY = {"json": {}, "text": ""}
EMPTY_EVENTS: list = []

TOKENS = ("access_token", "refresh_token")
NO_NEW_EMAILS = "No new emails"


def _rows(conn: sa.Connection, sql: str, **params: Any) -> Iterator[list[sa.Row]]:
    """Rows of `sql` (which selects `id` first and has `WHERE id > :after`) in batches."""
    after = None
    while True:
        rows = conn.execute(
            sa.text(sql), {"after": after or "00000000-0000-0000-0000-000000000000", **params}
        ).all()
        if not rows:
            return
        yield rows
        after = rows[-1][0]


def _visible_count(data: Any) -> int:
    if not isinstance(data, dict):
        return 0
    return sum(
        len(v) for t, v in data.items() if isinstance(v, dict) and not str(t).startswith("_")
    )


def _fernet():
    from cryptography.fernet import Fernet

    from app.core.config import settings

    if not settings.TOKEN_ENCRYPTION_KEY:
        raise RuntimeError(
            "TOKEN_ENCRYPTION_KEY is needed to move the stored mail tokens (keep the old "
            "value in the environment while this migration runs)."
        )
    return Fernet(settings.TOKEN_ENCRYPTION_KEY.encode())


def upgrade() -> None:
    from app.core.crypto import encrypt

    conn = op.get_bind()

    op.add_column(
        "workspaces",
        sa.Column("record_count", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column(
        "runs",
        sa.Column("no_new_emails", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    for table, (_, _, cols) in TABLES.items():
        for col, _, _ in cols:
            op.add_column(table, sa.Column(f"{col}_enc", sa.LargeBinary(), nullable=True))
    for tok in TOKENS:
        op.add_column(
            "mail_connections", sa.Column(f"{tok}_enc_v1", sa.LargeBinary(), nullable=True)
        )

    for table, (owner_kind, owner_col, cols) in TABLES.items():
        select_cols = ", ".join(f"{c}::text" if k == "json" else c for c, k, _ in cols)
        extra = ""
        if table == "mail_connections":
            extra = ", access_token_enc, refresh_token_enc"
        sql = (
            f"SELECT id, {owner_col}, {select_cols}{extra} FROM {table} "
            f"WHERE id > CAST(:after AS uuid) ORDER BY id LIMIT {BATCH}"
        )
        sets = [f"{c}_enc = :{c}_enc" for c, _, _ in cols]
        if table == "workspaces":
            sets.append("record_count = :record_count")
        if table == "runs":
            sets.append("no_new_emails = :no_new_emails")
        if table == "mail_connections":
            sets += [f"{t}_enc_v1 = :{t}_enc_v1" for t in TOKENS]
        update = sa.text(f"UPDATE {table} SET {', '.join(sets)} WHERE id = :id").bindparams(
            *[sa.bindparam(f"{c}_enc", type_=sa.LargeBinary()) for c, _, _ in cols],
            *(
                [sa.bindparam(f"{t}_enc_v1", type_=sa.LargeBinary()) for t in TOKENS]
                if table == "mail_connections"
                else []
            ),
        )
        fernet = None
        for rows in _rows(conn, sql):
            params = []
            for row in rows:
                row_id, owner_id, *values = row
                p: dict[str, Any] = {"id": row_id}
                for (col, kind, _), raw in zip(cols, values[: len(cols)], strict=True):
                    value = json.loads(raw) if (kind == "json" and raw is not None) else raw
                    label = f"{table}.{col}"
                    p[f"{col}_enc"] = (
                        None if value is None else encrypt(value, kind, label, owner_kind, owner_id)  # type: ignore[arg-type]
                    )
                    if table == "workspaces" and col == "data":
                        p["record_count"] = _visible_count(value)
                    if table == "runs" and col == "summary":
                        p["no_new_emails"] = value == NO_NEW_EMAILS
                if table == "mail_connections":
                    for tok, stored in zip(TOKENS, values[len(cols) :], strict=True):
                        if stored is None:
                            p[f"{tok}_enc_v1"] = None
                            continue
                        fernet = fernet or _fernet()
                        plain = fernet.decrypt(stored.encode()).decode()
                        p[f"{tok}_enc_v1"] = encrypt(
                            plain, "text", f"mail_connections.{tok}", "user", owner_id
                        )
                params.append(p)
            conn.execute(update, params)

    for table, (_, _, cols) in TABLES.items():
        for col, _, required in cols:
            if required:
                op.alter_column(table, f"{col}_enc", nullable=False)
            op.drop_column(table, col)
    for tok in TOKENS:
        op.drop_column("mail_connections", f"{tok}_enc")
        op.alter_column("mail_connections", f"{tok}_enc_v1", new_column_name=f"{tok}_enc")


def downgrade() -> None:
    from app.core.crypto import decrypt

    conn = op.get_bind()

    for table, (_, _, cols) in TABLES.items():
        for col, _, _ in cols:
            typ, _, default = OLD[(table, col)]
            op.add_column(
                table,
                sa.Column(
                    col,
                    typ,
                    nullable=True,
                    server_default=sa.text(default) if default else None,
                ),
            )
    for tok in TOKENS:
        op.add_column("mail_connections", sa.Column(f"{tok}_enc_v0", sa.Text(), nullable=True))

    for table, (owner_kind, owner_col, cols) in TABLES.items():
        extra = ", access_token_enc, refresh_token_enc" if table == "mail_connections" else ""
        enc_cols = ", ".join(f"{c}_enc" for c, _, _ in cols)
        sql = (
            f"SELECT id, {owner_col}, {enc_cols}{extra} FROM {table} "
            f"WHERE id > CAST(:after AS uuid) ORDER BY id LIMIT {BATCH}"
        )
        sets = [f"{c} = CAST(:{c} AS jsonb)" if k == "json" else f"{c} = :{c}" for c, k, _ in cols]
        if table == "mail_connections":
            sets += [f"{t}_enc_v0 = :{t}_enc_v0" for t in TOKENS]
        update = sa.text(f"UPDATE {table} SET {', '.join(sets)} WHERE id = :id")
        fernet = None
        for rows in _rows(conn, sql):
            params = []
            for row in rows:
                row_id, owner_id, *values = row
                p: dict[str, Any] = {"id": row_id}
                for (col, kind, _), blob in zip(cols, values[: len(cols)], strict=True):
                    label = f"{table}.{col}"
                    value = (
                        None if blob is None else decrypt(blob, kind, label, owner_kind, owner_id)  # type: ignore[arg-type]
                    )
                    if value is None and not OLD[(table, col)][1]:
                        value = EMPTY_EVENTS if (table, col) == ("runs", "events") else EMPTY[kind]
                    if kind == "json" and value is not None:
                        value = json.dumps(value)
                    p[col] = value
                if table == "mail_connections":
                    for tok, blob in zip(TOKENS, values[len(cols) :], strict=True):
                        if blob is None:
                            p[f"{tok}_enc_v0"] = None
                            continue
                        fernet = fernet or _fernet()
                        plain = decrypt(blob, "text", f"mail_connections.{tok}", "user", owner_id)
                        p[f"{tok}_enc_v0"] = fernet.encrypt(plain.encode()).decode()
                params.append(p)
            conn.execute(update, params)

    for table, (_, _, cols) in TABLES.items():
        for col, _, _ in cols:
            if not OLD[(table, col)][1]:
                op.alter_column(table, col, nullable=False)
            op.drop_column(table, f"{col}_enc")
    for tok in TOKENS:
        op.drop_column("mail_connections", f"{tok}_enc")
        op.alter_column("mail_connections", f"{tok}_enc_v0", new_column_name=f"{tok}_enc")
    op.drop_column("runs", "no_new_emails")
    op.drop_column("workspaces", "record_count")
