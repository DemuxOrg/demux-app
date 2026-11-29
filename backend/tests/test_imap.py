"""IMAP mailbox: folders, threads, search windows, read-only access, connect guard.

The mailbox runs against an in-memory imaplib stand-in (tests/imap_fake.py), which
fails any command that could change mail.
"""

import socket
from datetime import UTC, datetime, timedelta

import pytest

from app.mail import imap
from app.mail.base import MailboxError, ReconnectRequired
from app.mail.imap import (
    Folder,
    ImapConnectError,
    ImapLogin,
    ImapMailbox,
    StaticLogin,
    parse_fetch,
    parse_list,
    root_thread_id,
    searched_folders,
    thread_root,
)
from tests.imap_fake import FakeServer, email

NOW = datetime(2026, 11, 20, 12, tzinfo=UTC)
LOGIN = ImapLogin("imap.example.com", 993, "ssl", "me@example.com", "secret", "me@example.com")


def day(n: int) -> datetime:
    return NOW - timedelta(days=n)


def mailbox(server: FakeServer, password: str = "secret") -> ImapMailbox:
    login = ImapLogin(**{**LOGIN.__dict__, "password": password})
    return ImapMailbox(StaticLogin(login), connect_fn=lambda lg: server.client(lg.password))


@pytest.fixture
def server() -> FakeServer:
    s = FakeServer(
        flags={
            "INBOX": "\\HasNoChildren",
            "Sent": "\\HasNoChildren \\Sent",
            "Junk": "\\HasNoChildren \\Junk",
            "Archive": "\\HasNoChildren \\Archive",
        }
    )
    for name in s.flags:
        s.folders[name] = []
    # A thread across INBOX and Sent, with an attachment on the last message.
    s.add(
        "INBOX",
        email(
            "Shop <billing@shop.com>", "Invoice 1042", "Due: 120 EUR", day(5), mid="<a1@shop.com>"
        ),
        day(5),
    )
    s.add(
        "Sent",
        email(
            "Me <me@example.com>",
            "Re: Invoice 1042",
            "Paid today",
            day(4),
            to="billing@shop.com",
            mid="<a2@example.com>",
            reply_to="<a1@shop.com>",
            refs="<a1@shop.com>",
        ),
        day(4),
    )
    s.add(
        "INBOX",
        email(
            "Shop <billing@shop.com>",
            "Re: Invoice 1042",
            "Receipt attached",
            day(3),
            mid="<a3@shop.com>",
            reply_to="<a2@example.com>",
            refs="<a1@shop.com> <a2@example.com>",
            attachment="receipt.pdf",
        ),
        day(3),
        seen=False,
    )
    s.add(
        "INBOX",
        email(
            "Café <bonjour@cafe.fr>",
            "Votre reçu",
            "Merci pour votre café",
            day(2),
            mid="<c1@cafe.fr>",
        ),
        day(2),
    )
    s.add(
        "INBOX",
        email("Nobody <x@nowhere.test>", "No id", "invoice without a message id", day(1)),
        day(1),
    )
    s.add(
        "Junk",
        email("Spam <win@spam.test>", "Invoice winner", "invoice", day(1), mid="<j1@spam.test>"),
        day(1),
    )
    s.add(
        "Archive",
        email(
            "Vendor <ap@vendor.test>", "Invoice 999", "invoice 999", day(10), mid="<v1@vendor.test>"
        ),
        day(10),
    )
    s.add(
        "INBOX",
        email(
            "Vendor <ap@vendor.test>",
            "Invoice old",
            "old invoice",
            day(400),
            mid="<o1@vendor.test>",
        ),
        day(400),
    )
    note = email(
        "Me <me@example.com>", "Note to self", "the invoice", day(6), mid="<n1@example.com>"
    )
    s.add("INBOX", note, day(6))
    s.add("Sent", note, day(6))
    return s


# ------------------------------------------------------------------ the mailbox


async def test_search_groups_threads_newest_first_and_skips_junk(server):
    box = mailbox(server)
    found = await box.search("invoice", 10, after=day(30))
    subjects = [s.subject for s in found]
    # Newest first by the thread's last message; Junk left out; the old one outside the window.
    assert subjects == ["No id", "Invoice 1042", "Note to self", "Invoice 999"]
    invoice = found[1]
    assert invoice.message_count == 3
    assert invoice.senders == ["Shop <billing@shop.com>", "Me <me@example.com>"]
    assert invoice.snippet == "Receipt attached"
    assert invoice.thread_id == root_thread_id("<a1@shop.com>")
    await box.aclose()


async def test_get_thread_reads_both_folders_once_each(server):
    box = mailbox(server)
    thread = await box.get_thread(root_thread_id("<a1@shop.com>"))
    assert [m.subject for m in thread.messages] == [
        "Invoice 1042",
        "Re: Invoice 1042",
        "Re: Invoice 1042",
    ]
    assert [m.body for m in thread.messages] == ["Due: 120 EUR", "Paid today", "Receipt attached"]
    assert thread.messages[2].attachments == ["receipt.pdf"]
    assert thread.messages[1].to == ["billing@shop.com"]
    assert thread.messages[0].date == day(5)
    assert len({m.message_id for m in thread.messages}) == 3
    # A message stored in INBOX and Sent (sent to yourself) appears once.
    note = await box.get_thread(root_thread_id("<n1@example.com>"))
    assert len(note.messages) == 1


async def test_nothing_is_ever_changed(server):
    box = mailbox(server)
    for tid in await box.search_ids("", 20, after=day(30)):
        await box.get_thread(tid)
    await box.aclose()
    # The fake fails any SELECT, STORE or non-PEEK FETCH; the unread message stays unread.
    assert [m.uid for m in server.folders["INBOX"] if not m.seen] == [2]
    assert any(c.startswith("EXAMINE") for c in server.commands)
    assert server.commands[-1] == "LOGOUT"


async def test_date_window_is_exact(server):
    box = mailbox(server)
    ids = await box.search_ids("invoice", 10, after=day(5) - timedelta(hours=1), before=day(3))
    # Only the thread with a message in [day 5 - 1h, day 3): its first two messages.
    assert ids == [root_thread_id("<a1@shop.com>")]
    assert await box.search_ids("invoice", 10) != []  # no window: everything
    assert root_thread_id("<o1@vendor.test>") in await box.search_ids("old", 10)


async def test_fields_or_and_non_ascii(server):
    box = mailbox(server)
    cafe = root_thread_id("<c1@cafe.fr>")
    assert await box.search_ids("from:cafe.fr", 10, after=day(30)) == [cafe]
    assert await box.search_ids("café", 10, after=day(30)) == [cafe]  # sent as a literal
    assert any("CHARSET UTF-8" in c for c in server.commands)
    assert await box.search_ids_any(["from:cafe.fr", "from:vendor.test"], 10, after=day(30)) == [
        cafe,
        root_thread_id("<v1@vendor.test>"),
    ]
    assert await box.search_ids("from:me", 10, after=day(30)) == [
        root_thread_id("<a1@shop.com>"),
        root_thread_id("<n1@example.com>"),
    ]
    assert await box.search_ids("is:unread", 10, after=day(30)) == [root_thread_id("<a1@shop.com>")]


async def test_message_without_id_is_its_own_thread(server):
    box = mailbox(server)
    [tid] = await box.search_ids("subject:(no id)", 10, after=day(30))
    assert tid.startswith("u")
    thread = await box.get_thread(tid)
    assert [m.subject for m in thread.messages] == ["No id"]


async def test_count_received_leaves_out_sent_and_junk(server):
    box = mailbox(server)
    # INBOX: a1, a3, c1, no-id, note (5) + Archive v1; not Sent, not Junk, not the old one.
    assert await box.count_received(day(30), NOW) == 6


async def test_unknown_thread_is_not_found(server):
    box = mailbox(server)
    with pytest.raises(MailboxError):
        await box.get_thread(root_thread_id("<nope@x>"))
    with pytest.raises(MailboxError):
        await box.get_thread("garbage!")


async def test_rejected_password_requires_reconnect(server):
    box = mailbox(server, password="changed")
    with pytest.raises(ReconnectRequired):
        await box.search_ids("invoice", 10)


async def test_all_mail_folder_is_searched_alone():
    s = FakeServer(flags={"INBOX": "", "[Gmail]/All Mail": "\\All", "[Gmail]/Spam": "\\Junk"})
    for name in s.flags:
        s.folders[name] = []
    s.add("[Gmail]/All Mail", email("A <a@x.com>", "Hello", "hi", day(1), mid="<h1@x.com>"), day(1))
    box = mailbox(s)
    assert await box.search_ids("hello", 10, after=day(30)) == [root_thread_id("<h1@x.com>")]
    assert not any(c == "EXAMINE INBOX" for c in s.commands)


# ------------------------------------------------------------------ parsing


def test_parse_list_reads_flags_and_names():
    folders = parse_list(
        [
            b'(\\HasNoChildren) "/" INBOX',
            b'(\\HasNoChildren \\Sent) "/" "Sent Items"',
            b'(\\Noselect \\HasChildren) "/" "[Gmail]"',
            b'(\\HasNoChildren) "." "INBOX.Quoted \\"name\\""',
            (b'(\\HasNoChildren) "/" {9}', b"Odd/Name"),
            b"garbage",
        ]
    )
    assert [f.name for f in folders] == [
        "INBOX",
        "Sent Items",
        "[Gmail]",
        'INBOX.Quoted "name"',
        "Odd/Name",
    ]
    assert folders[1].sent and "\\noselect" in folders[2].uses


def test_searched_folders_skip_junk_trash_drafts_by_flag_or_name():
    folders = [
        Folder("Archive", frozenset()),
        Folder("INBOX.Spam", frozenset()),
        Folder("Deleted Items", frozenset()),
        Folder("Drafts", frozenset({"\\drafts"})),
        Folder("Sent", frozenset()),
        Folder("INBOX", frozenset()),
        Folder("Clients", frozenset()),
    ]
    assert [f.name for f in searched_folders(folders)] == ["INBOX", "Sent", "Archive", "Clients"]


def test_parse_fetch_joins_attributes_after_the_literal():
    items = parse_fetch(
        [
            (b'1 (INTERNALDATE "01-Feb-2026 10:00:00 +0000" BODY[] {3}', b"abc"),
            b" UID 42)",
            b'2 (UID 43 INTERNALDATE "01-Feb-2026 10:00:00 +0000" BODY[] "")',
        ]
    )
    assert [i.meta.endswith(b"UID 42)") for i in items] == [True, False]
    assert items[0].literal == b"abc" and items[1].literal is None


def test_thread_root_prefers_references_then_reply_to():
    from app.mail.imap import _parse

    assert (
        thread_root(_parse(b"References: <r1@x> <r2@x>\r\nIn-Reply-To: <r2@x>\r\n\r\n")) == "<r1@x>"
    )
    assert thread_root(_parse(b"In-Reply-To: <p@x>\r\nMessage-ID: <m@x>\r\n\r\n")) == "<p@x>"
    assert thread_root(_parse(b"Message-ID: <m@x>\r\n\r\n")) == "<m@x>"
    assert thread_root(_parse(b"Subject: none\r\n\r\n")) is None


# ------------------------------------------------------------------ connect guard


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.8",
        "192.168.1.2",
        "169.254.169.254",
        "::1",
        "::ffff:10.0.0.1",
        "100.64.0.1",
    ],
)
def test_private_addresses_are_refused(monkeypatch, address):
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    monkeypatch.setattr(
        socket, "getaddrinfo", lambda *a, **k: [(family, socket.SOCK_STREAM, 6, "", (address, 993))]
    )
    with pytest.raises(ImapConnectError) as e:
        imap.connect(LOGIN)
    assert e.value.code == "blocked_host"


def test_any_private_address_in_the_answer_is_refused(monkeypatch):
    answers = [("203.0.113.9", 993), ("10.0.0.1", 993)]
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", a_) for a_ in answers],
    )
    with pytest.raises(ImapConnectError) as e:
        imap._vetted_address("mail.example.com", 993, allow_private=False)
    assert e.value.code == "blocked_host"


def test_public_address_is_pinned(monkeypatch):
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.4.4", 993))],
    )
    assert imap._vetted_address("imap.example.com", 993, allow_private=False) == "8.8.4.4"


def test_unknown_host_is_unreachable(monkeypatch):
    def fail(*a, **k):
        raise socket.gaierror("no such host")

    monkeypatch.setattr(socket, "getaddrinfo", fail)
    with pytest.raises(ImapConnectError) as e:
        imap.connect(LOGIN)
    assert e.value.code == "unreachable"
