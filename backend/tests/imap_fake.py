"""An in-memory stand-in for an imaplib connection, for ImapMailbox tests.

It understands the commands ImapMailbox sends (LIST, EXAMINE, UID SEARCH with the
criteria imap_query.py emits, UID FETCH of header fields or a partial body) and answers
in imaplib's shapes. Every command is recorded, and anything that could change mail
(SELECT without readonly, STORE, COPY, EXPUNGE, a FETCH without PEEK) fails the test.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import format_datetime


@dataclass
class FakeMessage:
    uid: int
    raw: bytes
    date: datetime
    seen: bool = True


@dataclass
class FakeServer:
    folders: dict[str, list[FakeMessage]] = field(default_factory=dict)
    flags: dict[str, str] = field(default_factory=dict)  # folder → LIST flags
    password: str = "secret"
    commands: list[str] = field(default_factory=list)

    def add(self, folder: str, msg: EmailMessage, date: datetime, seen: bool = True) -> None:
        box = self.folders.setdefault(folder, [])
        box.append(FakeMessage(len(box) + 1, msg.as_bytes(), date, seen))

    def client(self, password: str) -> FakeImap:
        if password != self.password:
            from app.mail.imap import ImapConnectError

            raise ImapConnectError("auth_failed", "rejected")
        return FakeImap(self)


def email(
    frm: str,
    subject: str,
    body: str,
    date: datetime,
    *,
    to: str = "me@example.com",
    mid: str | None = None,
    refs: str | None = None,
    reply_to: str | None = None,
    attachment: str | None = None,
) -> EmailMessage:
    m = EmailMessage()
    m["From"], m["To"], m["Subject"], m["Date"] = frm, to, subject, format_datetime(date)
    if mid:
        m["Message-ID"] = mid
    if reply_to:
        m["In-Reply-To"] = reply_to
    if refs:
        m["References"] = refs
    m.set_content(body)
    if attachment:
        m.add_attachment(b"%PDF", maintype="application", subtype="pdf", filename=attachment)
    return m


_TOKEN = re.compile(rb'\(|\)|"((?:[^"\\]|\\.)*)"|\{(\d+)\}\r\n|[^\s()"]+')
_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _tokens(data: bytes) -> list:
    out, i = [], 0
    while i < len(data):
        if data[i : i + 1].isspace():
            i += 1
            continue
        m = _TOKEN.match(data, i)
        assert m, data[i:]
        if m.group(2) is not None:  # literal
            n = int(m.group(2))
            out.append(("str", data[m.end() : m.end() + n].decode()))
            i = m.end() + n
            continue
        if m.group(1) is not None:
            out.append(("str", re.sub(rb"\\(.)", rb"\1", m.group(1)).decode()))
        else:
            out.append(m.group(0).decode())
        i = m.end()
    return out


def _day(value: str) -> datetime:
    d, mon, y = value.split("-")
    return datetime(int(y), _MONTHS.index(mon) + 1, int(d), tzinfo=UTC)


class FakeImap:
    def __init__(self, server: FakeServer):
        self.server = server
        self.selected: str | None = None
        self.literal = None
        self.capabilities = ("IMAP4REV1",)
        self.untagged: dict[str, list[bytes]] = {}

    # --- imaplib surface ----------------------------------------------------

    def list(self):
        self.server.commands.append("LIST")
        lines = []
        for name in self.server.folders:
            flags = self.server.flags.get(name, "\\HasNoChildren")
            lines.append(f'({flags}) "/" "{name}"'.encode())
        return "OK", lines

    def select(self, mailbox: str, readonly: bool = False):
        assert readonly, "mail must only be opened read-only (EXAMINE)"
        name = mailbox.strip('"')
        self.server.commands.append(f"EXAMINE {name}")
        if name not in self.server.folders:
            return "NO", [b"no such folder"]
        self.selected = name
        self.untagged["UIDVALIDITY"] = [b"7"]
        return "OK", [str(len(self.server.folders[name])).encode()]

    def response(self, code: str):
        return code, self.untagged.pop(code, [None])

    def logout(self):
        self.server.commands.append("LOGOUT")
        return "BYE", []

    def uid(self, command: str, *args):
        command = command.upper()
        assert command in ("SEARCH", "FETCH"), f"{command} is not read-only"
        if command == "SEARCH":
            return self._search(args)
        return self._fetch(args[0], args[1])

    # --- SEARCH -------------------------------------------------------------

    def _search(self, args) -> tuple[str, list[bytes]]:
        raw = " ".join(args).encode()
        if self.literal is not None:
            chunks = []
            literator, self.literal = self.literal, None
            while True:
                try:
                    chunks.append(literator(b""))
                except StopIteration:
                    break
            raw = raw + b"".join(b"\r\n" + c for c in chunks)
        self.server.commands.append(f"SEARCH {raw!r}")
        tokens = _tokens(raw)
        if tokens[:2] == ["CHARSET", "UTF-8"]:
            tokens = tokens[2:]
        msgs = self.server.folders[self.selected or ""]
        hits = []
        for m in msgs:
            pos, ok = [0], True
            while ok and pos[0] < len(tokens):  # top-level keys are ANDed
                ok = self._eval(tokens, pos, m)
            if ok:
                hits.append(str(m.uid))
        return "OK", [" ".join(hits).encode()]

    def _eval(self, toks: list, pos: list[int], m: FakeMessage) -> bool:
        tok = toks[pos[0]]
        pos[0] += 1
        text = m.raw.decode("utf-8", "replace").lower()
        head = text.split("\n\n", 1)[0].replace("\r", "")

        def arg() -> str:
            t = toks[pos[0]]
            pos[0] += 1
            return t[1] if isinstance(t, tuple) else t

        def header(name: str) -> str:
            found = re.search(rf"^{re.escape(name.lower())}:(.*(?:\n[ \t].*)*)", head, re.M)
            return found.group(1) if found else ""

        if tok == "(":
            result = True
            while toks[pos[0]] != ")":
                result = self._eval(toks, pos, m) and result
            pos[0] += 1
            return result
        if tok == "OR":
            a = self._eval(toks, pos, m)
            b = self._eval(toks, pos, m)
            return a or b
        if tok == "ALL":
            return True
        if tok == "TEXT":
            return arg().lower() in text
        if tok in ("FROM", "TO", "CC", "BCC", "SUBJECT"):
            return arg().lower() in header(tok)
        if tok == "HEADER":
            name = arg()
            return arg().lower() in header(name)
        if tok == "SINCE":
            return m.date >= _day(arg())
        if tok == "BEFORE":
            return m.date < _day(arg())
        if tok == "UNSEEN":
            return not m.seen
        if tok == "SEEN":
            return m.seen
        raise AssertionError(f"unexpected search key {tok}")

    # --- FETCH --------------------------------------------------------------

    def _fetch(self, uid_set: str, items: str):
        self.server.commands.append(f"FETCH {items}")
        assert "BODY[" not in items and "RFC822" not in items, "fetch must PEEK"
        wanted = {int(u) for u in uid_set.split(",")}
        out: list = []
        for seq, m in enumerate(self.server.folders[self.selected or ""], start=1):
            if m.uid not in wanted:
                continue
            date = m.date.strftime("%d-%b-%Y %H:%M:%S +0000")
            if "HEADER.FIELDS" in items:
                head = m.raw.split(b"\n\n", 1)[0]
                keep = b"".join(
                    line + b"\n"
                    for line in head.split(b"\n")
                    if line.split(b":", 1)[0].lower()
                    in (b"message-id", b"references", b"in-reply-to")
                )
                literal = keep + b"\n"
                key = "BODY[HEADER.FIELDS (MESSAGE-ID REFERENCES IN-REPLY-TO)]"
            else:
                literal = m.raw
                key = "BODY[]<0>"
            # The UID after the literal, like some servers: it arrives in the trailer.
            meta = f'{seq} (INTERNALDATE "{date}" {key} {{{len(literal)}}}'.encode()
            out += [(meta, literal), f" UID {m.uid})".encode()]
        return "OK", out
