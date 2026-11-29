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


async def test_search_ids_any_is_one_combined_search():
    """A build ranks the union of its queries in one Gmail search (newest first)."""
    seen: list = []
    box = GmailMailbox(Tokens(), transport=httpx.MockTransport(handler(seen)))
    ids = await box.search_ids_any(["from:shop", "", "subject:order"], max_results=80)
    await box.aclose()
    searches = [r for r in seen if r.url.path.endswith("/threads")]
    assert ids == ["aaa111", "bbb222"]
    assert [r.url.params["q"] for r in searches][-1] == "((from:shop) OR (subject:order))"


async def test_search_ids_pages_500_at_a_time_back_to_the_window():
    """A build reaches years back: ids come 500 per request (Gmail's maximum), with the
    window's start as `after:`, until the build's limit."""
    seen: list = []

    def paged(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        start = int(request.url.params.get("pageToken") or 0)
        size = int(request.url.params["maxResults"])
        page = [{"id": f"t{i}"} for i in range(start, min(start + size, 2000))]
        more = {"nextPageToken": str(start + size)} if start + size < 2000 else {}
        return httpx.Response(200, json={"threads": page, **more})

    class Fresh:
        async def get(self, force_refresh=False):
            return "fresh"

    box = GmailMailbox(Fresh(), transport=httpx.MockTransport(paged))
    after = dt("2021-11-29T00:00:00Z")
    ids = await box.search_ids("invoice", max_results=1200, after=after)
    await box.aclose()
    assert len(ids) == 1200 and ids[0] == "t0" and ids[-1] == "t1199"
    assert [int(r.url.params["maxResults"]) for r in seen] == [500, 500, 200]
    assert seen[0].url.params["q"] == f"(invoice) after:{int(after.timestamp())}"
