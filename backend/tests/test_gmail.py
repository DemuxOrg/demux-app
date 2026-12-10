"""GmailMailbox against a mocked Gmail REST API (no network)."""

import base64

import httpx
import pytest

from app.mail.base import MailboxError, ReconnectRequired
from app.mail.gmail import GmailMailbox
from tests.helpers import dt


def b64(s: str) -> str:
    return base64.urlsafe_b64encode(s.encode()).decode().rstrip("=")


def msg(mid: str, ms: int, subject: str, body: str) -> dict:
    return {
        "id": mid,
        "internalDate": str(ms),
        "snippet": body[:20],
        "payload": {
            "mimeType": "text/plain",
            "headers": [
                {"name": "From", "value": "Shop <s@shop.example>"},
                {"name": "To", "value": "me@x.example"},
                {"name": "Subject", "value": subject},
            ],
            "body": {"data": b64(body)},
        },
    }


THREADS = {
    "aaa111": [
        msg("m1", 1760000000000, "Order 1", "first"),
        msg("m2", 1760100000000, "Re: Order 1", "second"),
    ],
    "bbb222": [msg("m3", 1760200000000, "Order 2", "third")],
}


class Tokens:
    def __init__(self):
        self.calls = []

    async def get(self, force_refresh=False):
        self.calls.append(force_refresh)
        return "fresh" if force_refresh else "stale"


def handler(seen: list):
    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.headers["Authorization"] != "Bearer fresh":
            return httpx.Response(401)
        path = request.url.path
        if path.endswith("/threads"):
            return httpx.Response(200, json={"threads": [{"id": t} for t in THREADS]})
        tid = path.rsplit("/", 1)[-1]
        return httpx.Response(200, json={"id": tid, "messages": THREADS[tid]})

    return handle


async def test_search_refreshes_token_and_builds_summaries():
    seen: list = []
    tokens = Tokens()
    box = GmailMailbox(tokens, transport=httpx.MockTransport(handler(seen)))
    hits = await box.search("order", max_results=10, after=dt("2026-01-01T00:00:00Z"))
    await box.aclose()
    assert [h.thread_id for h in hits] == ["aaa111", "bbb222"]
    assert hits[0].message_count == 2 and hits[0].subject == "Order 1"
    assert True in tokens.calls  # refreshed after the 401
    q = seen[1].url.params["q"]
    assert q.startswith("(order)") and "after:" in q


async def test_get_thread_parses_and_sorts():
    box = GmailMailbox(Tokens(), transport=httpx.MockTransport(handler([])))
    thread = await box.get_thread("aaa111")
    await box.aclose()
    assert [m.body for m in thread.messages] == ["first", "second"]
    assert thread.messages[0].to == ["me@x.example"]


async def test_persistent_401_means_reconnect():
    class Bad(Tokens):
        async def get(self, force_refresh=False):
            return "stale"

    box = GmailMailbox(Bad(), transport=httpx.MockTransport(handler([])))
    with pytest.raises(ReconnectRequired):
        await box.get_thread("aaa111")
    await box.aclose()


async def test_rejected_query_is_a_mailbox_error():
    """A query Gmail cannot parse (400) reaches the agent as a tool error, not a crash."""

    def bad_request(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"message": "Invalid query"}})

    box = GmailMailbox(Tokens(), transport=httpx.MockTransport(bad_request))
    with pytest.raises(MailboxError):
        await box.search("from:(", max_results=5)


async def test_a_failure_says_why_without_quoting_gmail():
    """The message is stored on the failed run and shown in /admin: the endpoint, the
    status and Google's reason code, never Google's message (it can quote the query)."""

    def rejected(request: httpx.Request) -> httpx.Response:
        error = {
            "code": 400,
            "message": "Invalid query: from:secret@shop.example",
            "errors": [{"reason": "invalidArgument", "message": "from:secret@shop.example"}],
            "status": "INVALID_ARGUMENT",
        }
        return httpx.Response(400, json={"error": error})

    box = GmailMailbox(Tokens(), transport=httpx.MockTransport(rejected))
    with pytest.raises(MailboxError) as info:
        await box.search_ids("from:secret@shop.example", max_results=5)
    assert str(info.value) == "Gmail rejected the request (threads, HTTP 400 invalidArgument)"


async def test_a_reason_that_is_not_a_code_is_dropped():
    def rejected(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"status": "no such thing: secret@x.example"}})

    box = GmailMailbox(Tokens(), transport=httpx.MockTransport(rejected))
    with pytest.raises(MailboxError) as info:
        await box.search_ids("anything", max_results=5)
    assert str(info.value) == "Gmail rejected the request (threads, HTTP 400)"


async def test_rate_limiting_that_never_ends_names_the_last_answer(monkeypatch):
    async def no_wait(_s):
        return None

    monkeypatch.setattr("app.mail.gmail.asyncio.sleep", no_wait)

    def limited(request: httpx.Request) -> httpx.Response:
        error = {"code": 429, "errors": [{"reason": "rateLimitExceeded"}]}
        return httpx.Response(429, json={"error": error})

    box = GmailMailbox(Tokens(), transport=httpx.MockTransport(limited))
    with pytest.raises(MailboxError) as info:
        await box.search_ids("anything", max_results=5)
    assert str(info.value) == "Gmail kept failing (threads, HTTP 429 rateLimitExceeded)"


async def test_a_rate_limit_retry_keeps_the_token(monkeypatch):
    """Only a 401 calls for a new access token: retrying after a 429 or a 5xx with a
    forced refresh cost a round trip to Google's token endpoint per retry (and a row
    lock on the shared connection), right when Gmail asks us to slow down."""

    async def no_wait(_s):
        return None

    monkeypatch.setattr("app.mail.gmail.asyncio.sleep", no_wait)
    answers = iter([httpx.Response(429), httpx.Response(503)])

    def flaky(request: httpx.Request) -> httpx.Response:
        return next(answers, None) or httpx.Response(200, json={"threads": [{"id": "t1"}]})

    tokens = Tokens()
    box = GmailMailbox(tokens, transport=httpx.MockTransport(flaky))
    assert await box.search_ids("anything", max_results=5) == ["t1"]
    await box.aclose()
    assert tokens.calls == [False, False, False]


async def test_a_401_after_a_rate_limit_still_refreshes(monkeypatch):
    async def no_wait(_s):
        return None

    monkeypatch.setattr("app.mail.gmail.asyncio.sleep", no_wait)
    first = iter([httpx.Response(429)])

    def handle(request: httpx.Request) -> httpx.Response:
        if (r := next(first, None)) is not None:
            return r
        if request.headers["Authorization"] != "Bearer fresh":
            return httpx.Response(401)
        return httpx.Response(200, json={"threads": [{"id": "t1"}]})

    tokens = Tokens()
    box = GmailMailbox(tokens, transport=httpx.MockTransport(handle))
    assert await box.search_ids("anything", max_results=5) == ["t1"]
    await box.aclose()
    assert tokens.calls == [False, False, True]


async def test_search_ids_any_is_one_combined_search():
    """A build ranks the union of its queries in one Gmail search (newest first)."""
    seen: list = []
    box = GmailMailbox(Tokens(), transport=httpx.MockTransport(handler(seen)))
    ids = await box.search_ids_any(["from:shop", "", "subject:order"], max_results=80)
    await box.aclose()
    searches = [r for r in seen if r.url.path.endswith("/threads")]
    assert ids == ["aaa111", "bbb222"]
    assert [r.url.params["q"] for r in searches][-1] == "((from:shop) OR (subject:order))"


@pytest.mark.parametrize(
    ("reason", "reconnect"),
    [
        ("insufficientPermissions", True),  # the grant lacks gmail.readonly
        ("dailyLimitExceeded", False),  # a quota: reconnecting would not help
        ("accessNotConfigured", False),  # the Gmail API is off in Demux's project
    ],
)
async def test_only_a_403_about_the_grant_asks_to_reconnect(reason, reconnect):
    def forbidden(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"error": {"code": 403, "errors": [{"reason": reason}]}})

    box = GmailMailbox(Tokens(), transport=httpx.MockTransport(forbidden))
    with pytest.raises(MailboxError) as info:
        await box.search_ids("anything", max_results=5)
    assert isinstance(info.value, ReconnectRequired) is reconnect
