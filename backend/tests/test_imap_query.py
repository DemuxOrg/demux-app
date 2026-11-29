"""Gmail search syntax → IMAP SEARCH criteria (IMAP mailboxes)."""

import pytest

from app.mail.imap_query import Arg, render, to_imap, to_imap_any


@pytest.mark.parametrize(
    ("gmail", "imap"),
    [
        # What the agent is asked to write.
        ("quote OR proposal OR invoice", 'OR TEXT "quote" OR TEXT "proposal" TEXT "invoice"'),
        ("from:amazon.com", 'FROM "amazon.com"'),
        (
            'subject:"order confirmed" from:shop.com',
            'SUBJECT "order confirmed" FROM "shop.com"',
        ),
        ("invoice AND paid", 'TEXT "invoice" TEXT "paid"'),
        ("(from:a.com OR from:b.com)", 'OR FROM "a.com" FROM "b.com"'),
        ("FROM:Shop.com", 'FROM "Shop.com"'),
        ("to:x@y.com cc:z.com bcc:w.com", 'TO "x@y.com" CC "z.com" BCC "w.com"'),
        # Gmail's precedence: OR binds tighter than the implicit AND.
        ("invoice from:a.com OR from:b.com", 'TEXT "invoice" OR FROM "a.com" FROM "b.com"'),
        (
            "(from:a.com subject:order) OR from:b.com",
            'OR (FROM "a.com" SUBJECT "order") FROM "b.com"',
        ),
        # Gmail-only syntax.
        ("{invoice receipt}", 'OR TEXT "invoice" TEXT "receipt"'),
        ("subject:(dinner movie)", 'SUBJECT "dinner" SUBJECT "movie"'),
        ("from:(a.com OR b.com)", 'OR FROM "a.com" FROM "b.com"'),
        ("from:{a.com b.com} paid", 'OR FROM "a.com" FROM "b.com" TEXT "paid"'),
        ("list:news.shop.com", 'HEADER List-Id "news.shop.com"'),
        ("deliveredto:me@x.com", 'HEADER Delivered-To "me@x.com"'),
        ("rfc822msgid:<abc@x>", 'HEADER Message-ID "<abc@x>"'),
        ("is:unread is:starred is:read", "UNSEEN FLAGGED SEEN"),
        ("larger:10M smaller:500k size:1000", "LARGER 10485760 SMALLER 512000 LARGER 1000"),
        # Dropped (the window is applied by the mailbox; dropping only broadens).
        ("(from:a.com OR from:b.com) newer_than:30d", 'OR FROM "a.com" FROM "b.com"'),
        ("invoice after:2026/01/01 before:2026/02/01", 'TEXT "invoice"'),
        ("label:work in:inbox is:important has:attachment filename:pdf", ""),
        ("invoice -newsletter -from:noreply", 'TEXT "invoice"'),
        ("-(spam OR junk) bill", 'TEXT "bill"'),
        ("a OR (b OR -c)", 'OR TEXT "a" TEXT "b"'),
        ("from:me invoice", 'TEXT "invoice"'),
        ("subject: hello", 'TEXT "hello"'),
        ("larger:huge", ""),
        # Not fields: searched as text.
        (
            "visit https://x.com at 10:30",
            'TEXT "visit" TEXT "https://x.com" TEXT "at" TEXT "10:30"',
        ),
        # Quotes and backslashes are escaped.
        ('subject:"say \\ hi"', 'SUBJECT "say \\\\ hi"'),
        # Malformed input never fails.
        ('"unterminated phrase', 'TEXT "unterminated phrase"'),
        ("((", ""),
        ("(a", 'TEXT "a"'),
        ("a)", 'TEXT "a"'),
        ("OR OR a", 'TEXT "a"'),
        ("a OR", 'TEXT "a"'),
        ("{}", ""),
        ('""', ""),
        ("", ""),
    ],
)
def test_to_imap(gmail, imap):
    assert render(to_imap(gmail)) == imap


def test_from_me_is_the_mailbox_address():
    assert render(to_imap("from:me OR to:me", me="me@shop.com")) == (
        'OR FROM "me@shop.com" TO "me@shop.com"'
    )


def test_searched_text_is_marked_and_keeps_non_ascii():
    tokens = to_imap("subject:reçu facture")
    assert tokens == ["SUBJECT", "reçu", "TEXT", "facture"]
    assert [isinstance(t, Arg) for t in tokens] == [False, True, False, True]


def test_any_of_several_queries():
    assert render(to_imap_any(["from:a.com", "subject:(x y)"])) == (
        'OR FROM "a.com" (SUBJECT "x" SUBJECT "y")'
    )
    # One query that matches everything: the union is everything.
    assert to_imap_any(["from:a.com", "label:work"]) == []
    assert to_imap_any([]) == []
