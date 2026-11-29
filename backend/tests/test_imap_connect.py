"""IMAP connections: settings lookup, sign-in check, saving, reconnecting, limits.

The sign-in itself (app/mail/imap.py, against a fake server) is in test_imap.py; here
`imap.check_login` is replaced, so no network is used.
"""

import pytest
from sqlalchemy import select

from app.auth.crypto import decrypt
from app.auth.tokens import ConnectionImapLogin
from app.mail import discovery, imap
from app.mail.base import ReconnectRequired
from app.mail.imap import ImapConnectError, ImapMailbox
from app.models import MailConnection, MailProvider
from app.services import connections
from app.services.workspaces import create_workspace

ME = "/api/v1/me"
FORM = {
    "email": "jane@example.com",
    "password": "s3cret pass",
    "host": "IMAP.Example.com",
    "port": 993,
    "security": "ssl",
}


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    """No DNS or HTTP lookups: unknown domains fall through to the probe (test_discovery)."""

    async def no_mx(domain):
        return [], True

    async def nothing(*a, **k):
        return None

    monkeypatch.setattr(discovery, "mx_hosts", no_mx)
    for name in ("srv_target", "fetch_autoconfig", "fetch_ispdb"):
        monkeypatch.setattr(discovery, name, nothing)


@pytest.fixture(autouse=True)
def _fresh_limits():
    connections._attempts.clear()
    yield
    connections._attempts.clear()


@pytest.fixture
def logins(monkeypatch):
    """Every sign-in succeeds (unless a test says otherwise); records the logins."""
    seen: list[imap.ImapLogin] = []

    def check(login, **_):
        seen.append(login)

    monkeypatch.setattr(imap, "check_login", check)
    return seen


def refuse(monkeypatch, code: str):
    def check(login, **_):
        raise ImapConnectError(code, "nope")

    monkeypatch.setattr(imap, "check_login", check)


async def _waiting(session, user_id) -> MailConnection | None:
    return await connections.next_connection(session, user_id)


# ------------------------------------------------------------------ settings lookup


async def test_me_lists_imap_among_providers(client):
    assert "imap" in (await client.get(ME)).json()["mail_providers"]


async def test_known_provider_needs_an_app_password(client):
    resp = await client.post(f"{ME}/mailboxes/imap/settings", json={"email": "Jo@Yahoo.com"})
    body = resp.json()
    assert resp.status_code == 200
    assert body["server"] == {
        "host": "imap.mail.yahoo.com",
        "port": 993,
        "security": "ssl",
        "username": "Jo@Yahoo.com",
    }
    assert (body["provider_name"], body["login"], body["verified"]) == (
        "Yahoo Mail",
        "app_password",
        True,
    )
    assert body["help_url"]


async def test_gmail_points_to_the_google_button(client):
    body = (
        await client.post(f"{ME}/mailboxes/imap/settings", json={"email": "a@gmail.com"})
    ).json()
    assert body["oauth"] == "gmail"  # Google is configured in tests


async def test_company_domain_on_google_workspace_gets_the_google_button(client, monkeypatch):
    async def google_mx(domain):
        return ["smtp.google.com"], True

    monkeypatch.setattr(discovery, "mx_hosts", google_mx)
    resp = await client.post(f"{ME}/mailboxes/imap/settings", json={"email": "jihad@usedemux.com"})
    body = resp.json()
    assert (body["source"], body["provider_name"], body["oauth"]) == (
        "mx",
        "Google Workspace",
        "gmail",
    )
    assert body["server"]["host"] == "imap.gmail.com"  # the app-password fallback


async def test_provider_without_imap_has_no_server(client):
    body = (
        await client.post(f"{ME}/mailboxes/imap/settings", json={"email": "a@proton.me"})
    ).json()
    assert body["server"] is None and body["login"] == "unsupported"


async def test_unknown_domain_probes_imap_then_mail(client, monkeypatch):
    probed: list[str] = []

    def probe(host, port=993, **_):
        probed.append(host)
        return host.startswith("mail.")

    monkeypatch.setattr(imap, "probe_tls", probe)
    body = (await client.post(f"{ME}/mailboxes/imap/settings", json={"email": "me@acme.io"})).json()
    assert sorted(probed) == ["imap.acme.io", "mail.acme.io"]
    assert body["server"]["host"] == "mail.acme.io" and body["verified"] is True

    monkeypatch.setattr(imap, "probe_tls", lambda *a, **k: False)
    body = (await client.post(f"{ME}/mailboxes/imap/settings", json={"email": "me@acme.io"})).json()
    assert body["server"]["host"] == "imap.acme.io" and body["verified"] is False


async def test_settings_need_access(client, no_access):
    resp = await client.post(f"{ME}/mailboxes/imap/settings", json={"email": "a@b.com"})
    assert resp.status_code == 402


# ------------------------------------------------------------------ connect


async def test_connect_signs_in_then_saves_for_the_next_workspace(
    client, session, dev_user, logins
):
    resp = await client.post(f"{ME}/mailboxes/imap", json=FORM)
    assert resp.status_code == 200, resp.json()
    [login] = logins
    assert (login.host, login.username, login.password) == (
        "imap.example.com",
        "jane@example.com",
        "s3cret pass",
    )
    waiting = [m for m in resp.json()["mailboxes"] if m["workspace_id"] is None]
    assert len(waiting) == 1  # replaced the Gmail the dev user started with
    assert waiting[0]["provider"] == "imap" and waiting[0]["email"] == "jane@example.com"
    assert waiting[0]["imap"] == {
        "host": "imap.example.com",
        "port": 993,
        "security": "ssl",
        "username": "jane@example.com",
    }
    conn = await _waiting(session, dev_user.id)
    assert conn.provider is MailProvider.IMAP
    assert conn.account_id == "imap:jane@example.com@imap.example.com"
    assert (
        decrypt(conn.password_enc) == "s3cret pass" and conn.refresh_token_enc == conn.password_enc
    )
    assert connections.usable(conn)

    # The new workspace takes it, and the worker opens an IMAP mailbox for it.
    ws = await create_workspace(session, dev_user.id, "invoices")
    conn = await connections.for_workspace(session, dev_user.id, ws.id)
    box = connections.open_mailbox(connections.ConnectionRef(conn.id, conn.provider))
    assert isinstance(box, ImapMailbox)


async def test_a_separate_username_is_used_to_sign_in(client, logins):
    resp = await client.post(f"{ME}/mailboxes/imap", json={**FORM, "username": "jane42"})
    assert resp.status_code == 200
    assert logins[0].username == "jane42" and logins[0].email == "jane@example.com"


async def test_rejected_password_is_reported_and_nothing_saved(
    client, session, dev_user, monkeypatch
):
    refuse(monkeypatch, "auth_failed")
    resp = await client.post(f"{ME}/mailboxes/imap", json={**FORM, "email": "jo@yahoo.com"})
    assert resp.status_code == 400
    error = resp.json()["error"]
    assert error["code"] == "imap_auth_failed"
    assert "app password" in error["message"]
    conn = await _waiting(session, dev_user.id)
    assert conn.provider is MailProvider.GMAIL  # the earlier one is untouched


@pytest.mark.parametrize(
    "code", ["unreachable", "tls_failed", "blocked_host", "starttls_unsupported"]
)
async def test_connect_failures_keep_their_reason(client, monkeypatch, code):
    refuse(monkeypatch, code)
    resp = await client.post(f"{ME}/mailboxes/imap", json=FORM)
    assert resp.status_code == 400 and resp.json()["error"]["code"] == f"imap_{code}"


@pytest.mark.parametrize(
    ("change", "status"),
    [
        ({"port": 25}, 422),
        ({"port": 465}, 422),
        ({"host": "localhost"}, 422),
        ({"host": "10.0.0.1"}, 422),
        ({"host": "http://imap.example.com"}, 422),
        ({"email": "not-an-address"}, 422),
        ({"password": ""}, 422),
        ({"security": "none"}, 422),
    ],
)
async def test_bad_settings_are_refused_before_any_sign_in(client, logins, change, status):
    resp = await client.post(f"{ME}/mailboxes/imap", json={**FORM, **change})
    assert resp.status_code == status
    assert logins == []


async def test_starttls_on_143_is_allowed(client, logins):
    resp = await client.post(
        f"{ME}/mailboxes/imap", json={**FORM, "port": 143, "security": "starttls"}
    )
    assert resp.status_code == 200
    assert (logins[0].port, logins[0].security) == (143, "starttls")


async def test_connect_needs_access(client, no_access, logins):
    assert (await client.post(f"{ME}/mailboxes/imap", json=FORM)).status_code == 402
    assert logins == []


async def test_sign_in_attempts_are_limited(client, logins):
    for _ in range(connections.ATTEMPTS):
        assert (await client.post(f"{ME}/mailboxes/imap", json=FORM)).status_code == 200
    resp = await client.post(f"{ME}/mailboxes/imap", json=FORM)
    assert resp.status_code == 429 and resp.json()["error"]["code"] == "too_many_attempts"
    assert len(logins) == connections.ATTEMPTS


# ------------------------------------------------------------------ reconnect


async def _imap_workspace(client, session, dev_user):
    await client.post(f"{ME}/mailboxes/imap", json=FORM)
    ws = await create_workspace(session, dev_user.id, "invoices")
    conn = await connections.for_workspace(session, dev_user.id, ws.id)
    conn.needs_reconnect = True
    await session.flush()
    return ws, conn


async def test_reconnect_with_a_new_password(client, session, dev_user, logins):
    ws, conn = await _imap_workspace(client, session, dev_user)
    resp = await client.post(
        f"{ME}/mailboxes/imap",
        json={**FORM, "password": "new one", "workspace_id": str(ws.id)},
    )
    assert resp.status_code == 200
    await session.refresh(conn)
    assert not conn.needs_reconnect and decrypt(conn.password_enc) == "new one"
    # Still one waiting connection at most: reconnecting never creates one.
    rows = (
        await session.scalars(select(MailConnection).where(MailConnection.user_id == dev_user.id))
    ).all()
    assert [r.workspace_id for r in rows] == [ws.id]


@pytest.mark.parametrize("change", [{"host": "imap.other.com"}, {"username": "someone-else"}])
async def test_reconnect_must_be_the_same_account(client, session, dev_user, logins, change):
    ws, conn = await _imap_workspace(client, session, dev_user)
    count = len(logins)
    resp = await client.post(
        f"{ME}/mailboxes/imap", json={**FORM, **change, "workspace_id": str(ws.id)}
    )
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "wrong_account"
    assert len(logins) == count  # refused before signing in


async def test_reconnecting_a_gmail_workspace_over_imap_is_refused(
    client, session, dev_user, logins
):
    ws = await create_workspace(session, dev_user.id, "invoices")  # takes the dev user's Gmail
    resp = await client.post(f"{ME}/mailboxes/imap", json={**FORM, "workspace_id": str(ws.id)})
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "wrong_account"


async def test_reconnecting_another_users_workspace_is_404(other_client, session, dev_user, logins):
    ws = await create_workspace(session, dev_user.id, "invoices")
    resp = await other_client.post(
        f"{ME}/mailboxes/imap", json={**FORM, "workspace_id": str(ws.id)}
    )
    assert resp.status_code == 404
    assert logins == []


# ------------------------------------------------------------------ the worker's login


async def test_stored_login_is_read_when_needed(client, session, session_factory, dev_user, logins):
    await client.post(f"{ME}/mailboxes/imap", json={**FORM, "port": 143, "security": "starttls"})
    conn = await _waiting(session, dev_user.id)
    login = await ConnectionImapLogin(session_factory, conn.id).get()
    assert (login.host, login.port, login.security, login.password, login.email) == (
        "imap.example.com",
        143,
        "starttls",
        "s3cret pass",
        "jane@example.com",
    )
    conn.needs_reconnect = True
    await session.flush()
    with pytest.raises(ReconnectRequired):
        await ConnectionImapLogin(session_factory, conn.id).get()


async def test_disconnecting_forgets_the_password(client, session, dev_user, logins):
    ws, conn = await _imap_workspace(client, session, dev_user)
    me = (await client.delete(f"{ME}/mailboxes/{conn.id}")).json()
    [box] = me["mailboxes"]
    assert box["connected"] is False and box["imap"]["host"] == "imap.example.com"
    await session.refresh(conn)
    assert conn.password_enc is None
