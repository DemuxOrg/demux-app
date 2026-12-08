"""Encryption of user data at rest (app/core/crypto.py, docs/DATA_SECURITY.md).

- Values round-trip, are bound to their owner and column, and detect tampering.
- Key rotation: old keys still read, new writes use the current key.
- The database holds no plaintext: every encrypted column is checked raw.
- Encrypted attributes can't be used in SQL by mistake.
- The session token decides; a session cookie signature mismatch is only logged.
"""

import base64
import os
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text

from app.auth.session import secret_fingerprint, sign_session_token
from app.core import crypto
from app.core.config import Env, settings
from app.models import (
    AccessGrant,
    AuthSession,
    Change,
    MailConnection,
    Run,
    RunKind,
    RunStatus,
    Snapshot,
    User,
    Workspace,
)
from app.models.workspace import WORKSPACE_DATA
from app.services import store

SECRET = "Invoice 4471 from Acme Clinic"
OWNER = uuid.uuid4()


def _key() -> str:
    return base64.b64encode(os.urandom(32)).decode()


# ------------------------------------------------------------------ primitives


@pytest.mark.parametrize(
    ("kind", "value"),
    [
        ("text", SECRET),
        ("text", ""),
        ("json", {"loan": {"a": {"amount": 12.5, "who": "Rana"}}}),
        ("json", []),
        ("json", {"big": [SECRET] * 2000}),  # compressed before encryption
    ],
)
def test_roundtrip(kind, value):
    blob = crypto.encrypt(value, kind, "workspaces.data", "workspace", OWNER)
    assert blob[0] == crypto.VERSION
    assert SECRET.encode() not in blob
    assert crypto.decrypt(blob, kind, "workspaces.data", "workspace", OWNER) == value


def test_same_value_encrypts_differently_each_time():
    a = crypto.encrypt(SECRET, "text", "workspaces.prompt", "workspace", OWNER)
    b = crypto.encrypt(SECRET, "text", "workspaces.prompt", "workspace", OWNER)
    assert a != b  # random nonce: equal values can't be spotted in the table


@pytest.mark.parametrize(
    "where",
    [
        ("workspaces.prompt", "workspace", uuid.uuid4()),  # another workspace
        ("workspaces.guide", "workspace", OWNER),  # another column
        ("workspaces.prompt", "user", OWNER),  # another owner kind
    ],
)
def test_value_is_bound_to_its_owner_and_column(where):
    blob = crypto.encrypt(SECRET, "text", "workspaces.prompt", "workspace", OWNER)
    with pytest.raises(crypto.DecryptionError):
        crypto.decrypt(blob, "text", *where)


def test_tampering_is_detected():
    blob = bytearray(crypto.encrypt(SECRET, "text", "workspaces.prompt", "workspace", OWNER))
    blob[-1] ^= 1
    with pytest.raises(crypto.DecryptionError):
        crypto.decrypt(bytes(blob), "text", "workspaces.prompt", "workspace", OWNER)


def test_key_rotation(monkeypatch):
    old, new = _key(), _key()
    monkeypatch.setattr(settings, "DATA_ENCRYPTION_KEY", old)
    blob = crypto.encrypt(SECRET, "text", "workspaces.prompt", "workspace", OWNER)

    monkeypatch.setattr(settings, "DATA_ENCRYPTION_KEY", new)
    with pytest.raises(crypto.DecryptionError):  # the old key is gone: unreadable
        crypto.decrypt(blob, "text", "workspaces.prompt", "workspace", OWNER)

    monkeypatch.setattr(settings, "DATA_ENCRYPTION_OLD_KEYS", old)
    assert crypto.decrypt(blob, "text", "workspaces.prompt", "workspace", OWNER) == SECRET
    assert not crypto.is_current(blob)
    fresh = crypto.encrypt(SECRET, "text", "workspaces.prompt", "workspace", OWNER)
    assert crypto.is_current(fresh)


@pytest.mark.parametrize("value", ["", "not base64!", base64.b64encode(b"short").decode()])
def test_missing_or_bad_key_is_refused(monkeypatch, value):
    monkeypatch.setattr(settings, "DATA_ENCRYPTION_KEY", value)
    with pytest.raises(RuntimeError, match="DATA_ENCRYPTION_KEY"):
        crypto.encrypt(SECRET, "text", "workspaces.prompt", "workspace", OWNER)


def test_production_needs_the_data_key(monkeypatch):
    monkeypatch.setattr(settings, "ENV", Env.PROD)
    monkeypatch.setattr(settings, "BETTER_AUTH_SECRET", "")
    settings.require_production_secrets()  # optional: only logs a mismatch
    monkeypatch.setattr(settings, "DATA_ENCRYPTION_KEY", "")
    with pytest.raises(RuntimeError, match="DATA_ENCRYPTION_KEY"):
        settings.require_production_secrets()


def test_encrypted_attributes_cannot_be_used_in_sql():
    with pytest.raises(TypeError, match="encrypted"):
        _ = Workspace.prompt == SECRET
    with pytest.raises(TypeError, match="encrypted"):
        select(Change.id).where(Change.record_type)


# ------------------------------------------------------------------ the database


async def _everything(session, user: User) -> Workspace:
    """A workspace with every encrypted column filled with SECRET."""
    ws = Workspace(
        user_id=user.id,
        name=f"Bills {SECRET}",
        prompt=f"track {SECRET}",
        data={"invoice": {"i1": {"title": SECRET, "_sources": [{"message_id": "m1"}]}}},
        guide=f"guide {SECRET}",
        app_html=f"<p>{SECRET}</p>",
        config={"queries": [f"from:{SECRET}"]},
        last_error=f"error {SECRET}",
    )
    session.add(ws)
    await session.flush()
    session.add(
        Run(
            workspace_id=ws.id,
            kind=RunKind.EDIT,
            status=RunStatus.DONE,
            input={"text": f"remove {SECRET}"},
            events=[{"label": f"Saved {SECRET}"}],
            summary=f"Added {SECRET}",
            error=f"failed {SECRET}",
        )
    )
    await store.take_snapshot(session, ws.id, None)
    data, _, changes = store.apply_save(
        ws.data,
        "invoice",
        [{"id": "i2", "fields": {"title": SECRET}, "source_message_ids": ["m2"]}],
        seen_messages={"m2": "t2"},
    )
    await store.persist_data(session, ws.id, None, data, changes)
    conn = (
        await session.scalars(select(MailConnection).where(MailConnection.user_id == user.id))
    ).one()
    conn.email = f"{SECRET}@example.com"
    conn.access_token = f"ya29.{SECRET}"
    conn.refresh_token = f"1//{SECRET}"
    await session.flush()
    return ws


async def test_database_holds_no_plaintext(session, dev_user):
    await _everything(session, dev_user)
    tables = ("workspaces", "runs", "changes", "snapshots", "mail_connections")
    for table in tables:
        rows = (await session.execute(text(f"SELECT * FROM {table}"))).mappings().all()
        assert rows, table
        for row in rows:
            for column, value in row.items():
                raw = bytes(value) if isinstance(value, bytes | memoryview) else str(value)
                needle = SECRET.encode() if isinstance(raw, bytes) else SECRET
                assert needle not in raw, f"{table}.{column} holds plaintext"


async def test_values_read_back_through_the_models(session, dev_user):
    ws_id, user_id = (await _everything(session, dev_user)).id, dev_user.id
    session.expire_all()  # read from the database, not the instances in memory
    ws = await session.get(Workspace, ws_id)
    assert ws.prompt == f"track {SECRET}" and ws.guide == f"guide {SECRET}"
    assert ws.data["invoice"]["i2"]["title"] == SECRET and ws.record_count == 2
    assert ws.config == {"queries": [f"from:{SECRET}"]}
    run = (await session.scalars(select(Run).where(Run.workspace_id == ws.id))).one()
    assert run.input == {"text": f"remove {SECRET}"} and run.summary == f"Added {SECRET}"
    snap = (await session.scalars(select(Snapshot).where(Snapshot.workspace_id == ws.id))).one()
    assert snap.data["invoice"]["i1"]["title"] == SECRET
    change = (await session.scalars(select(Change).where(Change.workspace_id == ws.id))).one()
    assert (change.record_type, change.record_id, change.op) == ("invoice", "i2", "create")
    conn = (
        await session.scalars(select(MailConnection).where(MailConnection.user_id == user_id))
    ).one()
    assert conn.refresh_token == f"1//{SECRET}"


async def test_a_value_copied_to_another_workspace_does_not_decrypt(session, dev_user):
    a = await _everything(session, dev_user)
    b = Workspace(user_id=dev_user.id, name="b", prompt="b")
    session.add(b)
    await session.flush()
    b.data_enc = a.data_enc  # someone with write access swaps ciphertexts
    with pytest.raises(crypto.DecryptionError):
        WORKSPACE_DATA.open(b.data_enc, b.id)


async def test_new_rows_are_encrypted_before_their_id_exists(session, dev_user):
    """A new workspace is its own key's owner: it gets its id at insert time."""
    ws = Workspace(user_id=dev_user.id, prompt=SECRET, name="n", data={"t": {"a": {}}})
    assert ws.id is None and ws.prompt == SECRET and ws.record_count == 1
    session.add(ws)
    await session.flush()
    assert ws.id is not None and SECRET.encode() not in ws.prompt_enc
    assert WORKSPACE_DATA.open(ws.data_enc, ws.id) == {"t": {"a": {}}}


async def test_reencrypt_moves_every_value_to_the_current_key(session, dev_user, monkeypatch):
    from app.core.reencrypt import reencrypt

    old, new = _key(), _key()
    monkeypatch.setattr(settings, "DATA_ENCRYPTION_KEY", old)
    ws_id, user_id = (await _everything(session, dev_user)).id, dev_user.id
    monkeypatch.setattr(settings, "DATA_ENCRYPTION_KEY", new)
    monkeypatch.setattr(settings, "DATA_ENCRYPTION_OLD_KEYS", old)

    counts = await reencrypt(session)
    assert counts["workspaces"] == 7 and counts["mail_connections"] == 3
    assert all(counts.values())
    monkeypatch.setattr(settings, "DATA_ENCRYPTION_OLD_KEYS", "")  # the old key is dropped
    session.expire_all()
    ws = await session.get(Workspace, ws_id)
    assert ws.prompt == f"track {SECRET}" and crypto.is_current(ws.data_enc)
    conn = (
        await session.scalars(select(MailConnection).where(MailConnection.user_id == user_id))
    ).one()
    assert conn.refresh_token == f"1//{SECRET}"
    assert (await reencrypt(session)) == dict.fromkeys(counts, 0)  # nothing left to do


async def test_reencrypt_commits_after_every_batch(session, dev_user, monkeypatch):
    """Each batch is committed (releasing its row locks), not the whole run at the end."""
    from app.core import reencrypt as module

    monkeypatch.setattr(module, "BATCH", 2)
    original, old = settings.DATA_ENCRYPTION_KEY, crypto.new_master_key()
    monkeypatch.setattr(settings, "DATA_ENCRYPTION_KEY", old)
    for i in range(5):
        session.add(Workspace(user_id=dev_user.id, name=f"w{i}", prompt="p", data={}))
    await session.flush()
    monkeypatch.setattr(settings, "DATA_ENCRYPTION_KEY", crypto.new_master_key())
    monkeypatch.setattr(settings, "DATA_ENCRYPTION_OLD_KEYS", f"{old},{original}")

    commits = 0

    async def commit() -> None:
        nonlocal commits
        commits += 1
        await session.flush()  # stands in for COMMIT inside the test's transaction

    counts = await module.reencrypt(session, commit=commit)
    assert counts["workspaces"] >= 5
    assert commits >= 3  # 5 workspaces in batches of 2, plus the other tables' batches


# ------------------------------------------------------------------ session cookie

COOKIE = "demux.session_token"


async def _session_token(session) -> str:
    user = User(email="signed@x.example", email_verified=True)
    session.add_all([user, AccessGrant(email="signed@x.example")])
    await session.flush()
    token = uuid.uuid4().hex
    session.add(
        AuthSession(user_id=user.id, token=token, expires_at=datetime.now(UTC) + timedelta(days=1))
    )
    await session.flush()
    return token


async def test_signed_cookie_is_accepted(client, session):
    token = await _session_token(session)
    client.cookies.set(COOKIE, sign_session_token(token))
    r = await client.get("/api/v1/me")
    assert r.status_code == 200 and r.json()["email"] == "signed@x.example"


@pytest.mark.parametrize("signature", ["c2lnbmF0dXJl", "forged"])
async def test_a_bad_signature_does_not_refuse_a_live_session(client, session, signature):
    """Refusing it signed every user out in production when the frontend and API held
    different BETTER_AUTH_SECRETs: the token, looked up in auth_sessions, decides."""
    token = await _session_token(session)
    client.cookies.set(COOKIE, f"{token}.{signature}")
    assert (await client.get("/api/v1/me")).status_code == 200


async def test_a_cookie_without_a_signature_part_is_refused(client, session):
    token = await _session_token(session)
    client.cookies.set(COOKIE, token)
    assert (await client.get("/api/v1/me")).status_code == 401


async def test_an_unknown_token_is_refused_whatever_its_signature(client, session):
    client.cookies.set(COOKIE, sign_session_token(uuid.uuid4().hex))
    assert (await client.get("/api/v1/me")).status_code == 401


async def test_a_secret_mismatch_is_logged_with_the_fingerprint(client, session, caplog):
    """The log names the API's fingerprint, never the secret or the token."""
    token = await _session_token(session)
    client.cookies.set(COOKIE, sign_session_token(token, "another-secret"))
    with caplog.at_level("WARNING", logger="app.auth.session"):
        assert (await client.get("/api/v1/me")).status_code == 200
    assert secret_fingerprint() in caplog.text
    assert token not in caplog.text
    assert settings.BETTER_AUTH_SECRET not in caplog.text


def test_secret_fingerprint_is_stable_and_short():
    assert secret_fingerprint("a") == secret_fingerprint("a")
    assert secret_fingerprint("a") != secret_fingerprint("b")
    assert len(secret_fingerprint("a")) == 8


async def test_production_accepts_sessions_without_the_secret(client, session, monkeypatch):
    token = await _session_token(session)
    monkeypatch.setattr(settings, "ENV", Env.PROD)
    monkeypatch.setattr(settings, "BETTER_AUTH_SECRET", "")
    client.cookies.set(COOKIE, sign_session_token(token, "whatever"))
    assert (await client.get("/api/v1/me")).status_code == 200
