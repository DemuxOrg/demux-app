"""Gmail search syntax → IMAP SEARCH criteria (RFC 3501 §6.4.4), for IMAP mailboxes.

The agent writes one query language, Gmail's, whatever mailbox a workspace reads (the
prompts ask for simple queries: plain words joined with OR, `from:<domain>`,
`subject:`). ImapMailbox translates them here, like kql.py does for Outlook:

- plain words and "exact phrases": `TEXT` (headers and body). IMAP matches substrings,
  case-insensitively, so a word also matches inside longer words: broader, never
  narrower;
- `from:` `to:` `cc:` `bcc:` `subject:`: the IMAP keys of the same name; `from:me` (and
  the others) is the mailbox's own address when it is known;
- `list:` `deliveredto:` `rfc822msgid:`: `HEADER List-Id` / `Delivered-To` / `Message-ID`;
- `is:unread` `is:read` `is:starred`: `UNSEEN` `SEEN` `FLAGGED`; `larger:` `smaller:`
  (`size:`): `LARGER` `SMALLER` in bytes (`10M`, `500K`);
- `OR`, `AND`, parentheses, `{a b}` (Gmail's OR group), `field:(a b)`: kept. As in
  Gmail, `OR` binds tighter than the implicit AND: `a b OR c` is `a AND (b OR c)`. IMAP
  writes `OR` as a prefix of two keys and an AND group in parentheses;
- dates (`after:`, `before:`, `newer_than:`, `older_than:`): dropped, the mailbox
  applies the date window itself;
- labels, folders, categories, `has:`, `filename:`, the other `is:`, and negated terms
  (`-word`): dropped. Dropping only ever broadens a search, and missing relevant mail
  is worse than reading a little more;
- an unknown `word:value` (a URL, a time like 10:30) is searched as text.

`to_imap` returns the criteria as tokens: plain `str` keywords (`OR`, `FROM`, `(`) and
`Arg` strings (what is searched for), which the mailbox sends quoted, or as literals
when they are not ASCII. An empty list means "every message" (the caller lists recent
mail instead). `render` writes ASCII criteria as one string (tests, logs never).
"""

import re
from dataclasses import dataclass

TEXT_FIELDS = {"from": "FROM", "to": "TO", "cc": "CC", "bcc": "BCC", "subject": "SUBJECT"}
HEADER_FIELDS = {"list": "List-Id", "deliveredto": "Delivered-To", "rfc822msgid": "Message-ID"}
FLAGS = {"unread": "UNSEEN", "read": "SEEN", "starred": "FLAGGED"}
SIZE_FIELDS = {"larger": "LARGER", "size": "LARGER", "smaller": "SMALLER"}
DROPPED_FIELDS = {
    "after",
    "before",
    "newer",
    "older",
    "newer_than",
    "older_than",
    "in",
    "label",
    "category",
    "is",
    "has",
    "filename",
    "around",
}
_SIZE = re.compile(r"^(\d+)([kmg]?)b?$", re.IGNORECASE)
_UNITS = {"": 1, "k": 1024, "m": 1024**2, "g": 1024**3}

# One Gmail token: a bracket, or an optionally negated, optionally fielded word/phrase.
_TOKEN = re.compile(
    r"""
    (?P<bracket>[(){}])
  | (?P<neg>[-+]?)
    (?:(?P<field>[A-Za-z_][A-Za-z0-9_]*):(?=[^\s]))?
    (?P<value>"[^"]*"?|[^\s(){}"]+|(?=[({]))
    """,
    re.VERBOSE,
)


class Arg(str):
    """A string IMAP searches for (sent quoted, or as a literal when not ASCII)."""


# ------------------------------------------------------------------ query tree


@dataclass
class _Key:
    tokens: list[str]  # e.g. ["FROM", Arg("amazon.com")] or ["UNSEEN"]


@dataclass
class _All:
    items: list["_Node"]


@dataclass
class _Any:
    items: list["_Node"]


_Node = _Key | _All | _Any


@dataclass
class _Tok:
    kind: str  # "(" ")" "{" "}" "OR" "AND" "term" "group" (a `field:(`)
    neg: str = ""
    field: str | None = None
    value: str = ""


def _tokens(query: str) -> list[_Tok]:
    out: list[_Tok] = []
    for m in _TOKEN.finditer(query):
        bracket = m.group("bracket")
        if bracket:
            out.append(_Tok(bracket))
            continue
        neg, field, value = m.group("neg"), m.group("field"), m.group("value")
        if not value:  # `field:(` or `field:{`: the field applies to the group after it
            out.append(_Tok("group", neg, field))
        elif field is None and neg == "" and value in ("OR", "AND"):
            out.append(_Tok(value))
        else:
            out.append(_Tok("term", neg, field, value))
    return out


def _clean(value: str) -> str:
    """The searched text: quotes stripped, no line breaks or control characters."""
    if value.startswith('"'):
        value = value[1:-1] if value.endswith('"') and len(value) > 1 else value[1:]
    return "".join(c if c.isprintable() else " " for c in value).strip()


def _term(tok: _Tok, field: str | None, me: str | None) -> _Node | None:
    """One translated term, or None when it is dropped."""
    if tok.neg == "-":
        return None
    phrase = tok.value.startswith('"')
    value = _clean(tok.value)
    if not value:
        return None
    if field is None:
        if not phrase and value.endswith(":"):  # "subject:" with nothing after it
            return None
        return _Key(["TEXT", Arg(value)])
    name = field.lower()
    if name in TEXT_FIELDS:
        if value.lower() == "me":  # Gmail's "the user": the mailbox's own address
            return _Key([TEXT_FIELDS[name], Arg(me)]) if me else None
        return _Key([TEXT_FIELDS[name], Arg(value)])
    if name in HEADER_FIELDS:
        return _Key(["HEADER", HEADER_FIELDS[name], Arg(value)])
    if name == "is" and value.lower() in FLAGS:
        return _Key([FLAGS[value.lower()]])
    if name in SIZE_FIELDS:
        m = _SIZE.match(value)
        if not m:
            return None
        return _Key([SIZE_FIELDS[name], str(int(m.group(1)) * _UNITS[m.group(2).lower()])])
    if name in DROPPED_FIELDS:
        return None
    return _Key(["TEXT", Arg(f"{field}:{value}")])


class _Parser:
    """Recursive descent over Gmail tokens. A dropped term (None) vanishes from its
    group, and a group left empty vanishes too."""

    def __init__(self, tokens: list[_Tok], me: str | None):
        self.toks = tokens
        self.i = 0
        self.me = me

    def peek(self) -> _Tok | None:
        return self.toks[self.i] if self.i < len(self.toks) else None

    def take(self) -> _Tok:
        tok = self.toks[self.i]
        self.i += 1
        return tok

    def all_of(self, field: str | None, close: str | None) -> _Node | None:
        """Terms joined by spaces or AND, until `close` (or the end)."""
        items: list[_Node] = []
        while (tok := self.peek()) is not None:
            if tok.kind in (")", "}"):
                if tok.kind == close:
                    break
                self.take()  # a stray closing bracket: ignored
                continue
            if tok.kind in ("AND", "OR"):  # dangling operator
                self.take()
                continue
            node = self.any_of(field, close)
            if node is not None:
                items.append(node)
        return _all(items)

    def any_of(self, field: str | None, close: str | None) -> _Node | None:
        """Gmail's OR binds tighter than AND: `a OR b OR c` is one alternative list."""
        items = [self.unary(field, close)]
        while (tok := self.peek()) is not None and tok.kind == "OR":
            self.take()
            nxt = self.peek()
            if nxt is None or nxt.kind in (")", "}", "OR", "AND"):
                break
            items.append(self.unary(field, close))
        kept = [n for n in items if n is not None]
        return _any(kept)

    def unary(self, field: str | None, close: str | None) -> _Node | None:
        tok = self.take()
        if tok.kind == "term":
            return _term(tok, tok.field or field, self.me)
        if tok.kind == "group":
            nxt = self.peek()
            if nxt is None or nxt.kind not in ("(", "{"):
                return None
            node = self.group(tok.field or field)
            return None if tok.neg == "-" else node
        if tok.kind in ("(", "{"):
            self.i -= 1
            return self.group(field)
        return None

    def group(self, field: str | None) -> _Node | None:
        opener = self.take().kind
        if opener == "(":
            node = self.all_of(field, ")")
        else:  # {a b c}: any of them
            items: list[_Node] = []
            while (tok := self.peek()) is not None and tok.kind != "}":
                if tok.kind in (")", "OR", "AND"):
                    self.take()
                    continue
                node = self.unary(field, "}")
                if node is not None:
                    items.append(node)
            node = _any(items)
        if self.peek() is not None:
            self.take()  # the closing bracket (a missing one is forgiven)
        return node


def _all(items: list[_Node]) -> _Node | None:
    flat: list[_Node] = []
    for n in items:
        flat += n.items if isinstance(n, _All) else [n]
    if not flat:
        return None
    return flat[0] if len(flat) == 1 else _All(flat)


def _any(items: list[_Node]) -> _Node | None:
    flat: list[_Node] = []
    for n in items:
        flat += n.items if isinstance(n, _Any) else [n]
    if not flat:
        return None
    return flat[0] if len(flat) == 1 else _Any(flat)


def _emit(node: _Node, top: bool = False) -> list[str]:
    if isinstance(node, _Key):
        return list(node.tokens)
    if isinstance(node, _All):
        inner = [t for n in node.items for t in _emit(n)]
        return inner if top else ["(", *inner, ")"]
    # IMAP's OR takes exactly two keys: OR a OR b c.
    out: list[str] = []
    for n in node.items[:-1]:
        out += ["OR", *_emit(n)]
    return out + _emit(node.items[-1])


def parse(query: str, me: str | None = None) -> _Node | None:
    """The query tree, or None when nothing is left (every message)."""
    return _Parser(_tokens(query), me).all_of(None, None)


def to_imap(query: str, me: str | None = None) -> list[str]:
    """IMAP SEARCH criteria tokens for a Gmail query; [] means every message.
    `me` is the mailbox's own address (for `from:me`)."""
    node = parse(query, me)
    return _emit(node, top=True) if node is not None else []


def to_imap_any(queries: list[str], me: str | None = None) -> list[str]:
    """Criteria matching any of `queries`; [] when one of them matches everything."""
    nodes = [parse(q, me) for q in queries if q.strip()]
    if not nodes or any(n is None for n in nodes):
        return []
    node = _any([n for n in nodes if n is not None])
    return _emit(node, top=True) if node is not None else []


def quote(value: str) -> str:
    """An IMAP quoted string (ASCII only; the mailbox sends other text as a literal)."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def is_ascii(tokens: list[str]) -> bool:
    return all(t.isascii() for t in tokens)


def render(tokens: list[str]) -> str:
    """The criteria as one IMAP string, `Arg`s quoted. ASCII criteria only."""
    out = " ".join(quote(t) if isinstance(t, Arg) else t for t in tokens)
    return out.replace("( ", "(").replace(" )", ")")
