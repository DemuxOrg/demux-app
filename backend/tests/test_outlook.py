"""OutlookMailbox against a mocked Microsoft Graph API (no network)."""

import httpx
import pytest

from app.mail.base import MailboxError, ReconnectRequired
from app.mail.outlook import OutlookMailbox
from tests.helpers import dt

FOLDERS = {
    "junkemail": "F-JUNK",
    "deleteditems": "F-DEL",
    "drafts": "F-DRAFTS",
    "sentitems": "F-SENT",
}


def m(mid, conv, received, *, folder="F-INBOX", draft=False, subject="Order", **kw):
    return {
        "id": mid,
        "conversationId": conv,
        "receivedDateTime": received,
        "sentDateTime": received,
        "parentFolderId": folder,
        "isDraft": draft,
        "subject": subject,
        "from": {"emailAddress": {"name": "Shop", "address": "s@shop.example"}},
        "toRecipients": [{"emailAddress": {"name": "Me", "address": "me@outlook.com"}}],
        "bodyPreview": f"preview {mid}",
        "body": kw.get("body", {"contentType": "text", "content": f"body of {mid}"}),
        "hasAttachments": kw.get("attachments", False),
    }


MESSAGES = [
    m("m5", "C3", "2026-11-20T10:00:00Z"),
    m("m4", "C1", "2026-11-19T10:00:00Z", subject="Re: Order 1"),
    m("m3", "C2", "2026-11-18T10:00:00Z", folder="F-JUNK"),
    m("m2", "C4", "2026-11-17T10:00:00Z", folder="F-DRAFTS", draft=True),
    m("m1", "C1", "2026-11-16T10:00:00Z", subject="Order 1", attachments=True),
    m("m0", "C5", "2026-11-01T10:00:00Z", folder="F-SENT"),
]


class Tokens:
    def __init__(self):
        self.calls = []

    async def get(self, force_refresh=False):
        self.calls.append(force_refresh)
        return "fresh" if force_refresh else "stale"


def graph(seen: list, *, messages=MESSAGES, page=3, require_fresh=False):
    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        token = request.headers["Authorization"]
        if require_fresh and token != "Bearer fresh":
            return httpx.Response(401, json={"error": {"code": "InvalidAuthenticationToken"}})
        assert 'IdType="ImmutableId"' in request.headers["Prefer"]
        path, q = request.url.path, request.url.params
        if path.startswith("/v1.0/me/mailFolders/"):
            return httpx.Response(200, json={"id": FOLDERS[path.rsplit("/", 1)[-1]]})
        if path.endswith("/attachments"):
            return httpx.Response(
                200,
                json={
                    "value": [
                        {"name": "invoice.pdf", "isInline": False},
                        {"name": "logo.png", "isInline": True},
                    ]
                },
            )
        assert path == "/v1.0/me/messages"
        flt = q.get("$filter", "")
        if flt.startswith("conversationId eq "):
            conv = flt.split("'")[1]
            return httpx.Response(
                200, json={"value": [x for x in messages if x["conversationId"] == conv]}
            )
        rows = list(messages)
        if "receivedDateTime ge" in flt:
            lo = flt.split("receivedDateTime ge ")[1].split(" ")[0]
            rows = [x for x in rows if x["receivedDateTime"] >= lo]
        if "receivedDateTime lt" in flt:
            hi = flt.split("receivedDateTime lt ")[1].split(" ")[0]
            rows = [x for x in rows if x["receivedDateTime"] < hi]
        skip = int(q.get("skip", "0"))
        body = {"value": rows[skip : skip + page]}
        if skip + page < len(rows):
            body["@odata.nextLink"] = (
                f"https://graph.microsoft.com/v1.0/me/messages?skip={skip + page}"
            )
        return httpx.Response(200, json=body)

    return handle


def _box(seen, **kw):
    return OutlookMailbox(Tokens(), transport=httpx.MockTransport(graph(seen, **kw)))


async def test_search_ids_translates_the_query_and_groups_conversations():
    seen: list = []
    box = _box(seen)
    ids = await box.search_ids("{order invoice} newer_than:7d", after=dt("2026-11-10T00:00:00Z"))
    # Newest first, one id per conversation; junk, drafts, older than the window skipped.
    assert ids == ["C3", "C1"]
    search = [r for r in seen if "$search" in r.url.params]
    assert search[0].url.params["$search"] == '"(order OR invoice)"'
    assert "$filter" not in search[0].url.params  # Graph cannot combine them


async def test_search_stops_paging_once_a_page_is_older_than_the_window():
    seen: list = []
    old = [m(f"o{i}", f"O{i}", f"2026-0{i + 1}-01T00:00:00Z") for i in range(6)]
    old.sort(key=lambda x: x["receivedDateTime"], reverse=True)
    box = _box(seen, messages=old, page=2)
    assert await box.search_ids("order", after=dt("2026-11-01T00:00:00Z")) == []
    assert len([r for r in seen if r.url.path == "/v1.0/me/messages"]) == 1


async def test_a_query_that_matches_everything_lists_recent_mail():
    seen: list = []
    box = _box(seen)
    ids = await box.search_ids("label:work", after=dt("2026-11-18T00:00:00Z"))
    assert ids == ["C3", "C1"]  # C2 is junk
    listed = [r for r in seen if r.url.path == "/v1.0/me/messages"][0]
    assert listed.url.params["$filter"] == "receivedDateTime ge 2026-11-18T00:00:00Z"
    assert listed.url.params["$orderby"] == "receivedDateTime desc"


async def test_search_ids_any_is_one_combined_search():
    seen: list = []
    box = _box(seen)
    await box.search_ids_any(["from:shop.com", "", "subject:order"], max_results=80)
    search = [r for r in seen if "$search" in r.url.params]
    assert len(search) == 1
    assert search[0].url.params["$search"] == '"(from:shop.com) OR (subject:order)"'


async def test_search_builds_summaries_from_the_conversation():
    seen: list = []
    box = _box(seen)
    [c3, c1] = await box.search("order", after=dt("2026-11-10T00:00:00Z"))
    assert (c1.thread_id, c1.message_count, c1.subject) == ("C1", 2, "Order 1")
    assert c1.senders == ["Shop <s@shop.example>"] and c1.snippet == "preview m4"
    assert c1.last_date == dt("2026-11-19T10:00:00Z") and c3.thread_id == "C3"


async def test_get_thread_reads_plain_text_and_attachment_names():
    seen: list = []
    html = {"contentType": "html", "content": "<p>Total <b>$12</b></p><style>x{}</style>"}
    msgs = [*MESSAGES[:4], m("m1", "C1", "2026-11-16T10:00:00Z", attachments=True, body=html)]
    box = _box(seen, messages=msgs)
    thread = await box.get_thread("C1")
    assert [x.message_id for x in thread.messages] == ["m1", "m4"]
    first = thread.messages[0]
    assert first.body == "Total $12" and first.attachments == ["invoice.pdf"]
    assert first.to == ["me@outlook.com"] and first.sender == "Shop <s@shop.example>"
    assert thread.messages[1].body == "body of m4" and thread.messages[1].attachments == []
    assert 'outlook.body-content-type="text"' in seen[-1].headers["Prefer"]


async def test_conversation_ids_are_escaped_in_the_filter():
    seen: list = []
    box = _box(seen)
    with pytest.raises(MailboxError):
        await box.get_thread("it's")
    flt = [r for r in seen if "$filter" in r.url.params][-1].url.params["$filter"]
    assert flt == "conversationId eq 'it''s'"


async def test_401_refreshes_the_token_once():
    seen: list = []
    tokens = Tokens()
    box = OutlookMailbox(tokens, transport=httpx.MockTransport(graph(seen, require_fresh=True)))
    assert await box.search_ids("order", after=dt("2026-11-10T00:00:00Z")) == ["C3", "C1"]
    assert tokens.calls[0] is False and True in tokens.calls


async def test_403_means_reconnect():
    def forbidden(request):
        return httpx.Response(403, json={"error": {"code": "ErrorAccessDenied"}})

    box = OutlookMailbox(Tokens(), transport=httpx.MockTransport(forbidden))
    with pytest.raises(ReconnectRequired):
        await box.search_ids("order")


async def test_a_403_not_about_the_grant_is_a_mailbox_error():
    def forbidden(request):
        return httpx.Response(403, json={"error": {"code": "ErrorQuotaExceeded"}})

    box = OutlookMailbox(Tokens(), transport=httpx.MockTransport(forbidden))
    with pytest.raises(MailboxError) as info:
        await box.search_ids("order")
    assert not isinstance(info.value, ReconnectRequired)


async def test_throttling_is_retried_after_retry_after():
    calls = {"n": 0}

    def throttled(request):
        if request.url.path.startswith("/v1.0/me/mailFolders/"):
            return httpx.Response(404)
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "0"})
        return httpx.Response(200, json={"value": [MESSAGES[0]]})

    box = OutlookMailbox(Tokens(), transport=httpx.MockTransport(throttled))
    assert await box.search_ids("order") == ["C3"]
    assert calls["n"] == 2


async def test_a_query_graph_rejects_is_a_mailbox_error():
    def bad(request):
        if request.url.path.startswith("/v1.0/me/mailFolders/"):
            return httpx.Response(200, json={"id": "F"})
        return httpx.Response(400, json={"error": {"code": "BadRequest"}})

    box = OutlookMailbox(Tokens(), transport=httpx.MockTransport(bad))
    with pytest.raises(MailboxError) as info:
        await box.search_ids("invoice")
    assert not isinstance(info.value, ReconnectRequired)
    # Stored on the failed run and shown in /admin: endpoint, status and Graph's code.
    assert str(info.value) == "Outlook rejected the request (messages, HTTP 400 BadRequest)"


async def test_throttling_that_never_ends_names_the_last_answer():
    def throttled(request):
        if request.url.path.startswith("/v1.0/me/mailFolders/"):
            return httpx.Response(200, json={"id": "F"})
        error = {"code": "ApplicationThrottled", "message": "for secret@x.example"}
        return httpx.Response(429, headers={"Retry-After": "0"}, json={"error": error})

    box = OutlookMailbox(Tokens(), transport=httpx.MockTransport(throttled))
    with pytest.raises(MailboxError) as info:
        await box.search_ids("invoice")
    assert str(info.value) == "Outlook kept failing (messages, HTTP 429 ApplicationThrottled)"


async def test_count_received_leaves_out_sent_drafts_and_junk():
    seen: list = []
    box = _box(seen)
    n = await box.count_received(dt("2026-11-01T00:00:00Z"), dt("2026-11-30T00:00:00Z"))
    assert n == 3  # m5, m4, m1 (m3 junk, m2 draft, m0 sent)
    flt = [r for r in seen if r.url.path == "/v1.0/me/messages"][0].url.params["$filter"]
    assert flt == (
        "receivedDateTime ge 2026-11-01T00:00:00Z and receivedDateTime lt 2026-11-30T00:00:00Z"
    )


# ------------------------------------------------------------------ web links

LINK = "https://outlook.office365.com/owa/?ItemID={}&exvsurl=1&viewmodel=ReadMessageItem"


def links_graph(seen: list, *, message_found=True):
    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path, q = request.url.path, request.url.params
        if path.startswith("/v1.0/me/mailFolders/"):
            return httpx.Response(200, json={"id": FOLDERS[path.rsplit("/", 1)[-1]]})
        if path.startswith("/v1.0/me/messages/"):
            assert q["$select"] == "webLink"
            if not message_found:
                return httpx.Response(404, json={"error": {"code": "ErrorItemNotFound"}})
            return httpx.Response(200, json={"id": "x", "webLink": LINK.format("m1")})
        assert path == "/v1.0/me/messages" and q["$filter"] == "conversationId eq 'C1'"
        assert "webLink" in q["$select"]
        return httpx.Response(
            200,
            json={
                "value": [
                    {**m("m4", "C1", "2026-11-19T10:00:00Z"), "webLink": LINK.format("m4")},
                    {**m("m1", "C1", "2026-11-16T10:00:00Z"), "webLink": LINK.format("m1")},
                    {**m("m6", "C1", "2026-11-21T10:00:00Z", folder="F-JUNK"), "webLink": "x"},
                ]
            },
        )

    return handle


async def test_web_link_asks_graph_for_the_message_link_only():
    seen: list = []
    box = OutlookMailbox(Tokens(), transport=httpx.MockTransport(links_graph(seen)))
    assert await box.web_link("AAMk/x+y=", "C1") == LINK.format("m1")
    assert len(seen) == 1
    assert seen[0].url.raw_path.startswith(b"/v1.0/me/messages/AAMk%2Fx%2By%3D?")


async def test_web_link_falls_back_to_the_conversations_newest_visible_message():
    seen: list = []
    box = OutlookMailbox(
        Tokens(), transport=httpx.MockTransport(links_graph(seen, message_found=False))
    )
    assert await box.web_link("gone", "C1") == LINK.format("m4")
