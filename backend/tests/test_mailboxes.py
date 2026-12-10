"""Mail connections: the Gmail and/or Outlook inboxes on a user's account.

Connect (Google and Microsoft OAuth, backend-owned), at most one inbox per provider,
choosing which one a workspace reads (asked only when both are connected), workspaces
sharing an inbox, deleting a workspace keeps it, disconnecting pauses the workspaces
reading it, reconnecting the same account while one does, and token refresh for both
providers.
"""

from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from app.api.routes.auth import NEXT_COOKIE, WORKSPACE_COOKIE
from app.auth import google, microsoft
from app.auth.crypto import decrypt, encrypt
from app.auth.oauth import Identity, TokenSet
from app.auth.session import STATE_COOKIE, make_state
from app.auth.tokens import ConnectionTokenProvider
from app.core.config import Env, settings
from app.mail.base import MailboxError, ReconnectRequired
from app.models import MailConnection, MailProvider, Workspace
from app.services import connections
from tests.helpers import add_mailbox
from tests.test_auth import COOKIE, _signed_in_user

URL = "/api/v1/workspaces"
LATER = datetime.now(UTC) + timedelta(hours=1)


@pytest.fixture
def outlook_configured(monkeypatch):
    monkeypatch.setattr(settings, "MICROSOFT_CLIENT_ID", "ms-client")
    monkeypatch.setattr(settings, "MICROSOFT_CLIENT_SECRET", "ms-secret")


def _fake_exchange(account_id: str, email: str, scope: str, refresh: str | None = "ref"):
    async def exchange(code):
        return TokenSet("acc", refresh, LATER), Identity(account_id, email, scope)

    return exchange


OUTLOOK_SCOPE = "https://graph.microsoft.com/Mail.Read https://graph.microsoft.com/User.Read"


async def _callback(client, provider: str, *, workspace=None, next_="new"):
    nonce, state = make_state()
    client.cookies.set(STATE_COOKIE, nonce, path="/api/v1/auth")
    client.cookies.set(NEXT_COOKIE, next_, path="/api/v1/auth")
    client.cookies.set(WORKSPACE_COOKIE, str(workspace or ""), path="/api/v1/auth")
    resp = await client.get(
        f"/api/v1/auth/{provider}/callback?code=c&state={state}", follow_redirects=False
    )
    return resp.headers["location"]


async def _gmail(session, user_id) -> MailConnection:
    conn = await connections.for_provider(session, user_id, MailProvider.GMAIL)
    assert conn is not None
    return conn


# ------------------------------------------------------------------ connect


async def test_new_account_must_connect_a_mailbox_first(client, session):
    _, cookie = await _signed_in_user(session, "nomail@x.example")
    client.cookies.set(COOKIE, cookie)
    resp = await client.post(URL, json={"prompt": "Track my invoices"})
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "mail_not_connected"


async def test_login_sends_signed_out_users_to_login(client, monkeypatch):
    monkeypatch.setattr(settings, "ENV", Env.DEV)
    for provider in ("google", "microsoft"):
        resp = await client.get(f"/api/v1/auth/{provider}/login", follow_redirects=False)
        assert resp.status_code == 302 and resp.headers["location"].endswith("/login")


async def test_gmail_login_redirects_to_google_with_offline_access(client):
    resp = await client.get("/api/v1/auth/google/login", follow_redirects=False)
    assert resp.status_code == 302
    q = parse_qs(urlparse(resp.headers["location"]).query)
    assert q["access_type"] == ["offline"] and q["prompt"] == ["select_account consent"]
    assert "gmail.readonly" in q["scope"][0]
    assert STATE_COOKIE in resp.cookies


async def test_outlook_login_redirects_to_microsoft(client, outlook_configured):
    resp = await client.get("/api/v1/auth/microsoft/login", follow_redirects=False)
    assert resp.status_code == 302
    url = urlparse(resp.headers["location"])
    assert url.netloc == "login.microsoftonline.com" and url.path == "/common/oauth2/v2.0/authorize"
    q = parse_qs(url.query)
    scopes = q["scope"][0].split()
    assert {"offline_access", "https://graph.microsoft.com/Mail.Read"} <= set(scopes)
    assert q["prompt"] == ["select_account"] and q["client_id"] == ["ms-client"]
    assert q["redirect_uri"] == ["http://localhost:8000/api/v1/auth/microsoft/callback"]


async def test_outlook_login_is_503_until_configured(client):
    resp = await client.get("/api/v1/auth/microsoft/login", follow_redirects=False)
    assert resp.status_code == 503
    assert resp.json()["error"]["code"] == "mail_not_configured"
    me = (await client.get("/api/v1/me")).json()
    assert me["mail_providers"] == ["gmail"]


async def test_unknown_provider_is_404(client):
    assert (await client.get("/api/v1/auth/yahoo/login")).status_code == 404


@pytest.mark.parametrize(("next_", "kept"), [("profile", "profile"), ("https://evil", "new")])
async def test_login_remembers_only_known_return_pages(client, next_, kept):
    resp = await client.get(f"/api/v1/auth/google/login?next={next_}", follow_redirects=False)
    assert resp.cookies[NEXT_COOKIE] == kept


async def test_callback_rejects_bad_state(client):
    client.cookies.set(STATE_COOKIE, "nonce", path="/api/v1/auth")
    resp = await client.get(
        "/api/v1/auth/microsoft/callback?code=c&state=bogus", follow_redirects=False
    )
    assert resp.headers["location"].endswith("/workspaces/new?error=bad_state&provider=outlook")
    # A failed attempt clears the one-time state, like a successful one.
    cleared = [h for h in resp.headers.get_list("set-cookie") if h.startswith(f"{STATE_COOKIE}=")]
    assert cleared and "Max-Age=0" in cleared[0]


async def test_callback_returns_to_the_page_it_started_from(client):
    client.cookies.set(NEXT_COOKIE, "profile", path="/api/v1/auth")
    resp = await client.get("/api/v1/auth/google/callback?error=access_denied")
    assert resp.headers["location"].endswith("/profile?error=denied&provider=gmail")


async def test_outlook_connects_to_the_account(client, session, monkeypatch, outlook_configured):
    """The inbox address can differ from the login email, which is kept. With one inbox,
    a new workspace reads it without being told."""
    _, cookie = await _signed_in_user(session, "login@x.example")
    client.cookies.set(COOKIE, cookie)
    monkeypatch.setattr(
        microsoft, "exchange_code", _fake_exchange("ms-1", "me@outlook.com", OUTLOOK_SCOPE)
    )
    location = await _callback(client, "microsoft")
    assert location.endswith("/workspaces/new?mail=connected&provider=outlook")
    me = (await client.get("/api/v1/me")).json()
    assert me["email"] == "login@x.example"
    [box] = me["mailboxes"]
    assert (box["provider"], box["email"], box["workspace_names"]) == (
        "outlook",
        "me@outlook.com",
        [],
    )
    assert box["needs_reconnect"] is False

    ws = (await client.post(URL, json={"prompt": "Track my invoices"})).json()
    detail = (await client.get(f"{URL}/{ws['id']}")).json()
    assert detail["mail_provider"] == "outlook" and detail["mailbox"]["id"] == box["id"]
    conn = await session.get(MailConnection, box["id"])
    assert decrypt(conn.refresh_token_enc) == "ref"
    [box] = (await client.get("/api/v1/me")).json()["mailboxes"]
    assert box["workspace_names"] == [ws["name"]]


async def test_callback_without_mail_scope_is_refused(client, session, monkeypatch):
    _, cookie = await _signed_in_user(session, "login@x.example")
    client.cookies.set(COOKIE, cookie)
    monkeypatch.setattr(google, "exchange_code", _fake_exchange("g-1", "a@gmail.com", "openid"))
    assert (await _callback(client, "google")).endswith("error=scope_missing&provider=gmail")
    assert (await client.get("/api/v1/me")).json()["mailboxes"] == []


async def test_gmail_and_outlook_both_connect(client, session, monkeypatch, outlook_configured):
    _, cookie = await _signed_in_user(session, "login@x.example")
    client.cookies.set(COOKIE, cookie)
    monkeypatch.setattr(
        microsoft, "exchange_code", _fake_exchange("ms-1", "b@outlook.com", OUTLOOK_SCOPE)
    )
    await _callback(client, "microsoft")
    monkeypatch.setattr(
        google, "exchange_code", _fake_exchange("g-1", "a@gmail.com", google.GMAIL_SCOPE)
    )
    await _callback(client, "google", next_="profile")
    me = (await client.get("/api/v1/me")).json()
    assert [(b["provider"], b["email"]) for b in me["mailboxes"]] == [
        ("gmail", "a@gmail.com"),
        ("outlook", "b@outlook.com"),
    ]


async def test_same_account_again_without_refresh_token_keeps_the_stored_one(session, dev_user):
    old = await _gmail(session, dev_user.id)
    conn = await connections.save(
        session,
        dev_user.id,
        old.provider,
        Identity(old.account_id, old.email, ""),
        TokenSet("new-access", None, LATER),
    )
    assert conn.id == old.id and decrypt(conn.refresh_token_enc) == "test-refresh-token"
    assert decrypt(conn.access_token_enc) == "new-access"


async def test_a_new_inbox_needs_a_refresh_token(session, dev_user):
    with pytest.raises(connections.NoRefreshTokenError):
        await connections.save(
            session,
            dev_user.id,
            MailProvider.OUTLOOK,
            Identity("ms-1", "x@outlook.com", ""),
            TokenSet("a", None, LATER),
        )
    assert await connections.for_provider(session, dev_user.id, MailProvider.OUTLOOK) is None


# ------------------------------------------------------------------ choosing


async def test_with_both_connected_a_workspace_must_choose(client, session, dev_user):
    await add_mailbox(session, dev_user.id, MailProvider.OUTLOOK, email="me@outlook.com")
    resp = await client.post(URL, json={"prompt": "Track my flights"})
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "choose_inbox"

    ws = (
        await client.post(URL, json={"prompt": "Track my flights", "mail_provider": "outlook"})
    ).json()
    detail = (await client.get(f"{URL}/{ws['id']}")).json()
    assert detail["mail_provider"] == "outlook"
    assert detail["mailbox"]["email"] == "me@outlook.com"


async def test_an_inbox_not_connected_cannot_be_chosen(client):
    resp = await client.post(URL, json={"prompt": "Track my flights", "mail_provider": "outlook"})
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "mail_not_connected"
    assert "Outlook" in resp.json()["error"]["message"]
    resp = await client.post(URL, json={"prompt": "Track my flights", "mail_provider": "yahoo"})
    assert resp.status_code == 422


async def test_an_inbox_that_needs_reconnecting_cannot_be_chosen(client, session, dev_user):
    (await _gmail(session, dev_user.id)).needs_reconnect = True
    await session.flush()
    resp = await client.post(URL, json={"prompt": "Track my flights"})
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "reconnect_required"


async def test_two_workspaces_share_one_inbox(client, session, dev_user):
    """No second connect: both workspaces read the account's Gmail."""
    first = (await client.post(URL, json={"prompt": "Track my invoices"})).json()
    second = (await client.post(URL, json={"prompt": "Track my flights"})).json()
    a = (await client.get(f"{URL}/{first['id']}")).json()["mailbox"]
    b = (await client.get(f"{URL}/{second['id']}")).json()["mailbox"]
    assert a["id"] == b["id"]
    [box] = (await client.get("/api/v1/me")).json()["mailboxes"]
    assert box["workspace_names"] == [first["name"], second["name"]]


async def test_deleting_a_workspace_keeps_the_inbox(client, session, dev_user):
    conn_id = (await _gmail(session, dev_user.id)).id
    ws = (await client.post(URL, json={"prompt": "Track my invoices"})).json()
    assert (await client.delete(f"{URL}/{ws['id']}")).status_code == 204
    session.expire_all()
    assert await session.get(MailConnection, conn_id) is not None
    resp = await client.post(URL, json={"prompt": "Track my invoices again"})
    assert resp.status_code == 201  # no need to connect again


async def test_another_users_mailbox_is_404(client, other_client, session, dev_user):
    conn = await _gmail(session, dev_user.id)
    assert (await other_client.delete(f"/api/v1/me/mailboxes/{conn.id}")).status_code == 404
    assert await session.get(MailConnection, conn.id) is not None


# ------------------------------------------------------------------ disconnect


async def test_disconnecting_pauses_only_the_workspaces_reading_it(client, session, dev_user):
    await add_mailbox(session, dev_user.id, MailProvider.OUTLOOK, email="me@outlook.com")
    gmail_ws = (
        await client.post(URL, json={"prompt": "Track my invoices", "mail_provider": "gmail"})
    ).json()
    outlook_ws = (
        await client.post(URL, json={"prompt": "Track my flights", "mail_provider": "outlook"})
    ).json()
    box = (await client.get(f"{URL}/{outlook_ws['id']}")).json()["mailbox"]

    me = (await client.delete(f"/api/v1/me/mailboxes/{box['id']}")).json()
    assert [m["provider"] for m in me["mailboxes"]] == ["gmail"]
    detail = (await client.get(f"{URL}/{outlook_ws['id']}")).json()
    assert detail["mail_provider"] == "outlook" and detail["mailbox"] is None
    resp = await client.post(f"{URL}/{outlook_ws['id']}/sync")
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "mail_not_connected"
    assert "Outlook" in resp.json()["error"]["message"]
    assert (await client.post(f"{URL}/{gmail_ws['id']}/sync")).status_code == 202


async def test_after_disconnecting_any_account_can_be_connected(
    client, session, dev_user, monkeypatch
):
    ws = (await client.post(URL, json={"prompt": "Track my invoices"})).json()
    conn = await _gmail(session, dev_user.id)
    await client.delete(f"/api/v1/me/mailboxes/{conn.id}")
    monkeypatch.setattr(
        google, "exchange_code", _fake_exchange("g-2", "new@gmail.com", google.GMAIL_SCOPE)
    )
    location = await _callback(client, "google", workspace=ws["id"], next_="workspace")
    assert location.endswith(f"/workspaces/{ws['id']}?mail=connected&provider=gmail")
    detail = (await client.get(f"{URL}/{ws['id']}")).json()
    assert detail["mailbox"]["email"] == "new@gmail.com"


# ------------------------------------------------------------------ reconnect


async def test_reconnect_must_be_the_same_account_while_a_workspace_reads_it(
    client, session, dev_user, monkeypatch
):
    ws = (await client.post(URL, json={"prompt": "Track my invoices"})).json()
    conn = await _gmail(session, dev_user.id)
    conn.needs_reconnect = True
    await session.flush()

    login = await client.get(
        f"/api/v1/auth/google/login?next=workspace&workspace={ws['id']}", follow_redirects=False
    )
    assert parse_qs(urlparse(login.headers["location"]).query)["login_hint"] == [conn.email]
    assert login.cookies[WORKSPACE_COOKIE] == ws["id"]

    monkeypatch.setattr(
        google, "exchange_code", _fake_exchange("other", "other@gmail.com", google.GMAIL_SCOPE)
    )
    location = await _callback(client, "google", workspace=ws["id"], next_="workspace")
    assert location.endswith(f"/workspaces/{ws['id']}?error=wrong_account&provider=gmail")
    await session.refresh(conn)
    assert conn.needs_reconnect is True and conn.email != "other@gmail.com"

    monkeypatch.setattr(
        google,
        "exchange_code",
        _fake_exchange(conn.account_id, conn.email, google.GMAIL_SCOPE, refresh="fresh"),
    )
    location = await _callback(client, "google", workspace=ws["id"], next_="workspace")
    assert location.endswith(f"/workspaces/{ws['id']}?mail=connected&provider=gmail")
    await session.refresh(conn)
    assert conn.needs_reconnect is False and decrypt(conn.refresh_token_enc) == "fresh"


async def test_an_inbox_no_workspace_reads_can_switch_account(session, dev_user):
    old = await _gmail(session, dev_user.id)
    conn = await connections.save(
        session,
        dev_user.id,
        MailProvider.GMAIL,
        Identity("g-2", "new@gmail.com", ""),
        TokenSet("a", "r2", LATER),
    )
    assert conn.id == old.id and (conn.account_id, conn.email) == ("g-2", "new@gmail.com")
    assert decrypt(conn.refresh_token_enc) == "r2"


async def test_returning_to_another_users_workspace_is_refused(
    client, session, dev_user, monkeypatch
):
    ws = (await client.post(URL, json={"prompt": "Track my invoices"})).json()  # dev user's
    mine = await _gmail(session, dev_user.id)
    _, cookie = await _signed_in_user(session, "intruder@x.example")
    client.cookies.set(COOKIE, cookie)  # from here on, another signed-in user
    resp = await client.get(
        f"/api/v1/auth/google/login?workspace={ws['id']}", follow_redirects=False
    )
    assert resp.status_code == 404
    # A forged cookie on the callback only connects the intruder's own inbox.
    monkeypatch.setattr(
        google, "exchange_code", _fake_exchange("x", "x@gmail.com", google.GMAIL_SCOPE)
    )
    await _callback(client, "google", workspace=ws["id"], next_="workspace")
    await session.refresh(mine)
    assert mine.email != "x@gmail.com"
    [box] = (await client.get("/api/v1/me")).json()["mailboxes"]
    assert box["email"] == "x@gmail.com" and box["workspace_names"] == []


async def test_a_workspace_without_inbox_reads_the_sample_in_dev(
    client, session, dev_user, monkeypatch
):
    monkeypatch.setattr(connections, "sample_mailbox", lambda: True)
    await client.delete(f"/api/v1/me/mailboxes/{(await _gmail(session, dev_user.id)).id}")
    ws = (await client.post(URL, json={"prompt": "Track my invoices"})).json()
    detail = (await client.get(f"{URL}/{ws['id']}")).json()
    assert detail["mail_provider"] is None and detail["mailbox"] is None


# ------------------------------------------------------------------ tokens


async def _expired(session, user_id, provider) -> MailConnection:
    conn = await add_mailbox(session, user_id, provider)
    conn.access_token_enc = encrypt("old")
    conn.refresh_token_enc = encrypt("ref-1")
    conn.token_expires_at = datetime.now(UTC) - timedelta(minutes=1)
    await session.flush()
    return conn


async def test_outlook_refresh_replaces_the_refresh_token(
    session, session_factory, dev_user, monkeypatch
):
    conn = await _expired(session, dev_user.id, MailProvider.OUTLOOK)
    seen = []

    async def refresh(token):
        seen.append(token)
        return TokenSet("acc-2", "ref-2", LATER)

    monkeypatch.setattr(microsoft, "refresh_access_token", refresh)
    assert await ConnectionTokenProvider(session_factory, conn.id).get() == "acc-2"
    await session.refresh(conn)
    assert seen == ["ref-1"] and decrypt(conn.refresh_token_enc) == "ref-2"


@pytest.mark.parametrize("provider", [MailProvider.GMAIL, MailProvider.OUTLOOK])
async def test_rejected_refresh_marks_needs_reconnect(
    session, session_factory, dev_user, monkeypatch, provider
):
    conn = await _expired(session, dev_user.id, provider)

    async def boom(refresh_token):
        raise ReconnectRequired("invalid_grant")

    monkeypatch.setattr(google, "refresh_access_token", boom)
    monkeypatch.setattr(microsoft, "refresh_access_token", boom)
    with pytest.raises(ReconnectRequired):
        await ConnectionTokenProvider(session_factory, conn.id).get()
    await session.refresh(conn)
    assert conn.needs_reconnect is True


class _Resp:
    def __init__(self, status, body):
        self.status_code, self._body = status, body

    def json(self):
        return self._body


@pytest.mark.parametrize(
    ("body", "raised"),
    [
        ({"error": "invalid_grant"}, ReconnectRequired),
        ({"error": "interaction_required"}, ReconnectRequired),
        # An expired client secret is the operator's problem: no reconnect for users.
        ({"error": "invalid_client"}, MailboxError),
    ],
)
async def test_microsoft_refresh_errors(monkeypatch, body, raised):
    class Client:
        def __init__(self, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def post(self, url, data):
            assert data["grant_type"] == "refresh_token" and "offline_access" in data["scope"]
            return _Resp(400, body)

    monkeypatch.setattr(microsoft.httpx, "AsyncClient", Client)
    with pytest.raises(raised) as info:
        await microsoft.refresh_access_token("r")
    if raised is MailboxError:
        assert not isinstance(info.value, ReconnectRequired)


@pytest.mark.parametrize(
    ("scope", "ok"),
    [
        ("https://graph.microsoft.com/Mail.Read https://graph.microsoft.com/User.Read", True),
        ("https%3A%2F%2Fgraph.microsoft.com%2Fmail.read", True),
        ("Mail.Read User.Read openid", True),
        ("https://graph.microsoft.com/User.Read openid", False),
        ("https://graph.microsoft.com/Mail.ReadBasic", False),
    ],
)
def test_microsoft_mail_scope(scope, ok):
    assert microsoft.has_mail_scope(scope) is ok


async def test_existing_workspaces_keep_reading_after_reconnect_needed(session, dev_user):
    """The scheduler skips only the workspaces whose inbox needs reconnecting."""
    from app.models.workspace import WorkspaceStatus
    from app.services import runs

    outlook = await add_mailbox(session, dev_user.id, MailProvider.OUTLOOK)
    ready = []
    for i, provider in enumerate((MailProvider.GMAIL, MailProvider.OUTLOOK)):
        ws = Workspace(user_id=dev_user.id, name=f"w{i}", prompt="p", mail_provider=provider)
        ws.status = WorkspaceStatus.READY
        session.add(ws)
        ready.append(ws)
    outlook.needs_reconnect = True
    await session.flush()
    due = await runs.workspaces_due_for_sync(session, 10)
    assert ready[0].id in due and ready[1].id not in due


async def test_runs_sharing_an_inbox_refresh_its_token_once(
    session, session_factory, dev_user, monkeypatch
):
    """Two workspaces' runs hold the same expired token: after a 401 each forces a
    refresh, but the second finds the token the first stored and uses it."""
    conn = await _expired(session, dev_user.id, MailProvider.OUTLOOK)
    conn.access_token_enc = encrypt("old")
    conn.token_expires_at = LATER
    await session.flush()
    calls = []

    async def refresh(token):
        calls.append(token)
        return TokenSet(f"acc-{len(calls) + 1}", f"ref-{len(calls) + 1}", LATER)

    monkeypatch.setattr(microsoft, "refresh_access_token", refresh)
    a = ConnectionTokenProvider(session_factory, conn.id)
    b = ConnectionTokenProvider(session_factory, conn.id)
    assert await a.get() == await b.get() == "old"
    assert await a.get(force_refresh=True) == "acc-2"
    assert await b.get(force_refresh=True) == "acc-2"
    assert calls == ["ref-1"]


def _token_client(module, respond):
    """An httpx.AsyncClient stand-in for a provider's token endpoint."""

    class Client:
        def __init__(self, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def post(self, url, data):
            return respond()

    return Client


@pytest.mark.parametrize(
    ("status", "body", "raised"),
    [
        (400, {"error": "invalid_grant"}, ReconnectRequired),  # revoked, or *Testing* 7 days
        # Demux's own credentials: the operator fixes them, users don't reconnect.
        (401, {"error": "invalid_client"}, MailboxError),
        (400, {"error": "unauthorized_client"}, MailboxError),
        (503, {}, MailboxError),  # Google is down: try again later
    ],
)
async def test_google_refresh_errors(monkeypatch, status, body, raised):
    monkeypatch.setattr(
        google.httpx, "AsyncClient", _token_client(google, lambda: _Resp(status, body))
    )
    with pytest.raises(raised) as info:
        await google.refresh_access_token("r")
    if raised is MailboxError:
        assert not isinstance(info.value, ReconnectRequired)


@pytest.mark.parametrize("module", [google, microsoft])
async def test_a_network_error_on_refresh_is_not_a_reconnect(monkeypatch, module):
    def unreachable():
        raise httpx.ConnectError("down")

    monkeypatch.setattr(module.httpx, "AsyncClient", _token_client(module, unreachable))
    with pytest.raises(MailboxError) as info:
        await module.refresh_access_token("r")
    assert not isinstance(info.value, ReconnectRequired)


# ------------------------------------------------------------------ expired grants


def _refresh_with(monkeypatch, fn):
    monkeypatch.setattr(google, "refresh_access_token", fn)
    monkeypatch.setattr(microsoft, "refresh_access_token", fn)


async def test_creating_a_workspace_on_an_expired_grant_asks_to_reconnect(
    session, session_factory, dev_user, monkeypatch
):
    """The grant died since the last refresh (Google's 7 days in *Testing*): the user is
    asked to reconnect before anything is built, not after a failed build."""
    from app.services import workspaces

    conn = await _expired(session, dev_user.id, MailProvider.GMAIL)

    async def dead(refresh_token):
        raise ReconnectRequired("invalid_grant")

    _refresh_with(monkeypatch, dead)
    with pytest.raises(connections.ReconnectRequiredError) as info:
        await workspaces.create_workspace(
            session, dev_user.id, "track orders", session_factory=session_factory
        )
    assert str(info.value) == "Gmail access expired. Reconnect Gmail before creating a workspace."
    await session.refresh(conn)
    assert conn.needs_reconnect is True


async def test_creating_a_workspace_refreshes_an_old_token_first(
    session, session_factory, dev_user, monkeypatch
):
    from app.services import workspaces

    conn = await _expired(session, dev_user.id, MailProvider.GMAIL)
    calls = []

    async def fresh(refresh_token):
        calls.append(refresh_token)
        return TokenSet("acc-2", None, LATER)

    _refresh_with(monkeypatch, fresh)
    ws = await workspaces.create_workspace(
        session, dev_user.id, "track orders", session_factory=session_factory
    )
    assert ws.mail_provider is MailProvider.GMAIL and calls == ["ref-1"]
    await session.refresh(conn)
    assert decrypt(conn.access_token_enc) == "acc-2" and not conn.needs_reconnect


async def test_a_provider_that_does_not_answer_lets_the_build_go_ahead(
    session, session_factory, dev_user, monkeypatch
):
    from app.services import workspaces

    await _expired(session, dev_user.id, MailProvider.GMAIL)

    async def down(refresh_token):
        raise MailboxError("Google token refresh failed (HTTP 503)")

    _refresh_with(monkeypatch, down)
    ws = await workspaces.create_workspace(
        session, dev_user.id, "track orders", session_factory=session_factory
    )
    assert ws.id is not None


async def test_try_again_on_an_expired_grant_asks_to_reconnect(
    session, session_factory, dev_user, monkeypatch
):
    from app.models.workspace import WorkspaceStatus
    from app.services import workspaces

    ws = Workspace(user_id=dev_user.id, name="w", prompt="p", mail_provider=MailProvider.GMAIL)
    ws.status = WorkspaceStatus.FAILED
    session.add(ws)
    await _expired(session, dev_user.id, MailProvider.GMAIL)

    async def dead(refresh_token):
        raise ReconnectRequired("invalid_grant")

    _refresh_with(monkeypatch, dead)
    with pytest.raises(connections.ReconnectRequiredError):
        await workspaces.rebuild_workspace(
            session, dev_user.id, ws.id, session_factory=session_factory
        )


async def test_keep_alive_refreshes_idle_grants_and_flags_dead_ones(
    session, session_factory, dev_user, monkeypatch
):
    """Run hourly by the worker: an idle grant is refreshed (so it never lapses), a dead
    one is marked at once, a recent one is left alone."""
    from app.auth.tokens import KEEP_ALIVE_AFTER, keep_alive

    now = datetime.now(UTC)
    gmail = await _expired(session, dev_user.id, MailProvider.GMAIL)
    gmail.token_expires_at = now - KEEP_ALIVE_AFTER - timedelta(hours=1)
    outlook = await _expired(session, dev_user.id, MailProvider.OUTLOOK)
    outlook.token_expires_at = now - KEEP_ALIVE_AFTER - timedelta(hours=1)
    from app.models import User

    someone = User(email="someone@demux.local", email_verified=True)
    session.add(someone)
    await session.flush()
    other = await _expired(session, someone.id, MailProvider.GMAIL)
    other.token_expires_at = now - timedelta(hours=2)  # used today: left alone
    await session.flush()
    seen = []

    async def google_refresh(token):
        seen.append("gmail")
        raise ReconnectRequired("invalid_grant")

    async def microsoft_refresh(token):
        seen.append("outlook")
        return TokenSet("acc-2", "ref-2", LATER)

    monkeypatch.setattr(google, "refresh_access_token", google_refresh)
    monkeypatch.setattr(microsoft, "refresh_access_token", microsoft_refresh)
    assert await keep_alive(session_factory, now) == (1, 1)
    assert sorted(seen) == ["gmail", "outlook"]
    for c in (gmail, outlook, other):
        await session.refresh(c)
    assert gmail.needs_reconnect is True
    assert outlook.needs_reconnect is False and decrypt(outlook.refresh_token_enc) == "ref-2"
    assert other.needs_reconnect is False

    seen.clear()
    assert await keep_alive(session_factory, now) == (0, 0)  # nothing idle or alive left
    assert seen == []
