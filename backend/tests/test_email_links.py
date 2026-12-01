"""Open email: `GET /workspaces/{id}/email?thread=…` redirects to the email in the inbox
the workspace reads (Gmail in the connected account, Outlook through Graph's webLink),
only for threads its records cite."""

from app.core.config import settings
from app.mail.base import MailboxError, ReconnectRequired
from app.models import Workspace
from app.models.connection import MailProvider
from app.services import connections
from tests.helpers import add_mailbox

URL = "/api/v1/workspaces"
GMAIL_THREAD = "18c0aa00bb11cc22"
OUTLOOK_THREAD = "AAQkADAwATM0MDAAMS1iNmVhLWUyADZiLTAwAi0wMAoAEACz/I6ZRAJ+eR5H9=="
LINK = "https://outlook.office365.com/owa/?ItemID=AAMk%2Fx&exvsurl=1&viewmodel=ReadMessageItem"


async def _workspace(client, session, thread, messages=("m1", "m2")):
    ws = (await client.post(URL, json={"prompt": "Track invoices"})).json()
    w = await session.get(Workspace, ws["id"])
    w.data = {
        "invoice": {
            "a": {
                "vendor": "Acme",
                "_sources": [{"message_id": m, "thread_id": thread} for m in messages],
            },
            "b": {"vendor": "Other", "_sources": [{"message_id": "x", "thread_id": "other"}]},
        }
    }
    await session.flush()
    return w


class FakeOutlook:
    def __init__(self, result):
        self.result = result
        self.asked = []
        self.closed = False

    async def web_link(self, message_id, conversation_id):
        self.asked.append((message_id, conversation_id))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

    async def aclose(self):
        self.closed = True


def _outlook(monkeypatch, result):
    box = FakeOutlook(result)
    monkeypatch.setattr(connections, "open_mailbox", lambda ref: box)
    return box


async def _use_outlook(session, w):
    await add_mailbox(session, w.user_id, MailProvider.OUTLOOK, email="me@outlook.com")
    w.mail_provider = MailProvider.OUTLOOK
    await session.flush()


async def test_gmail_opens_the_thread_in_the_connected_account(client, session):
    w = await _workspace(client, session, GMAIL_THREAD)
    resp = await client.get(f"{URL}/{w.short_id}/email", params={"thread": GMAIL_THREAD})
    assert resp.status_code == 302
    assert resp.headers["location"] == (
        f"https://mail.google.com/mail/u/?authuser=dev%40demux.local#all/{GMAIL_THREAD}"
    )


async def test_outlook_opens_the_newest_cited_message_in_outlook_on_the_web(
    client, session, monkeypatch
):
    w = await _workspace(client, session, OUTLOOK_THREAD)
    await _use_outlook(session, w)
    box = _outlook(monkeypatch, LINK)
    resp = await client.get(f"{URL}/{w.id}/email", params={"thread": OUTLOOK_THREAD})
    assert resp.status_code == 302 and resp.headers["location"] == LINK
    assert box.asked == [("m2", OUTLOOK_THREAD)] and box.closed
    assert "mail.google.com" not in resp.headers["location"]


async def test_outlook_needing_reconnect_goes_back_to_the_workspace(client, session, monkeypatch):
    w = await _workspace(client, session, OUTLOOK_THREAD)
    await _use_outlook(session, w)
    box = _outlook(monkeypatch, ReconnectRequired("token rejected"))
    resp = await client.get(f"{URL}/{w.id}/email", params={"thread": OUTLOOK_THREAD})
    assert resp.status_code == 302
    assert resp.headers["location"] == f"{settings.FRONTEND_URL}/workspaces/{w.short_id}"
    assert box.closed

    conn = await connections.for_workspace(session, w)
    conn.needs_reconnect = True
    await session.flush()
    resp = await client.get(f"{URL}/{w.id}/email", params={"thread": OUTLOOK_THREAD})
    assert resp.headers["location"] == f"{settings.FRONTEND_URL}/workspaces/{w.short_id}"
    assert len(box.asked) == 1  # not asked again: the connection is known to need it


async def test_outlook_errors_use_the_error_format(client, session, monkeypatch):
    w = await _workspace(client, session, OUTLOOK_THREAD)
    await _use_outlook(session, w)
    _outlook(monkeypatch, MailboxError("Outlook is unreachable"))
    resp = await client.get(f"{URL}/{w.id}/email", params={"thread": OUTLOOK_THREAD})
    assert resp.status_code == 502 and resp.json()["error"]["code"] == "mail_unavailable"

    _outlook(monkeypatch, None)  # neither the message nor its conversation is there
    resp = await client.get(f"{URL}/{w.id}/email", params={"thread": OUTLOOK_THREAD})
    assert resp.status_code == 404 and "no longer in Outlook" in resp.json()["error"]["message"]


async def test_only_threads_the_records_cite_open(client, session, other_client, monkeypatch):
    w = await _workspace(client, session, GMAIL_THREAD)
    box = _outlook(monkeypatch, LINK)
    assert (
        await client.get(f"{URL}/{w.id}/email", params={"thread": "18c0aa00ffffffff"})
    ).status_code == 404
    assert (await client.get(f"{URL}/{w.id}/email")).status_code == 422
    # Another user's workspace is 404, like everywhere else.
    resp = await other_client.get(f"{URL}/{w.id}/email", params={"thread": GMAIL_THREAD})
    assert resp.status_code == 404
    assert box.asked == []
