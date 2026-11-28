"""Gmail search syntax → KQL for Outlook (`$search` on Microsoft Graph)."""

import pytest

from app.mail.kql import search_param, to_kql


@pytest.mark.parametrize(
    ("gmail", "kql"),
    [
        # What the agent is asked to write: kept as is.
        ("quote OR proposal OR invoice", "quote OR proposal OR invoice"),
        ("from:amazon.com", "from:amazon.com"),
        ('subject:"order confirmed" from:shop.com', 'subject:"order confirmed" from:shop.com'),
        ("invoice AND paid", "invoice AND paid"),
        ("(from:a.com OR from:b.com)", "(from:a.com OR from:b.com)"),
        ("FROM:Shop.com", "from:Shop.com"),
        # Gmail-only syntax.
        ("{invoice receipt}", "(invoice OR receipt)"),
        ("subject:(dinner movie)", "(subject:dinner subject:movie)"),
        ("from:(a.com OR b.com)", "(from:a.com OR from:b.com)"),
        ("filename:pdf invoice", "attachment:pdf invoice"),
        # Dropped (the window is applied by the mailbox; dropping only broadens).
        ("(from:a.com OR from:b.com) newer_than:30d", "(from:a.com OR from:b.com)"),
        ("invoice after:2026/01/01 before:2026/02/01", "invoice"),
        ("label:work in:inbox is:unread has:attachment", ""),
        ("invoice -newsletter -from:noreply", "invoice"),
        ("-(spam OR junk) bill", "bill"),
        ("a OR (b OR -c)", "a OR (b)"),
        ("from:me invoice", "invoice"),
        ("subject: hello", "hello"),
        # Not fields: quoted so KQL does not read them as properties.
        ("visit https://x.com at 10:30", 'visit "https://x.com" at "10:30"'),
        # Malformed input never fails.
        ('"unterminated phrase', '"unterminated phrase"'),
        ("((", ""),
        ("(a", "(a)"),
        ("a)", "a"),
        ("OR OR a", "a"),
        ("{}", ""),
        ("", ""),
    ],
)
def test_to_kql(gmail, kql):
    assert to_kql(gmail) == kql


def test_search_param_quotes_the_whole_clause_and_escapes():
    assert search_param("from:a.com") == '"from:a.com"'
    assert search_param('subject:"a b" x\\y') == '"subject:\\"a b\\" x\\\\y"'
