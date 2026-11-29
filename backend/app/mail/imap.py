"""IMAP mailbox (read-only): any provider that serves IMAP, signed in with a password.

Same interface as GmailMailbox (app/mail/base.py), so the agent cannot tell them apart.
imaplib is blocking: every IMAP exchange runs in a thread, on one of a few connections
(`concurrency`, servers cap connections per account), each used by one call at a time.

- Read-only by construction: folders are opened with EXAMINE, bodies fetched with
  BODY.PEEK (no `\\Seen` flag is ever set), and no command that changes mail is sent.
- Folders: the `\\All` folder when the server has one (it holds everything but spam and
  trash, like Gmail's default search); otherwise every selectable folder except junk,
  trash and drafts (RFC 6154 special-use flags, else their usual names), INBOX and Sent
  first, at most MAX_FOLDERS.
- Threads: IMAP has none, so a thread is the messages sharing a root: the first
  Message-ID in `References`, else `In-Reply-To`, else the message's own Message-ID.
  The thread id encodes the root, so `get_thread` finds every message referencing it
  (`HEADER` searches) without any stored state. A message without a Message-ID is a
  thread of its own (its id encodes folder, UIDVALIDITY and UID).
- `search`, `search_ids`: the agent's Gmail-style query is translated to IMAP SEARCH
  criteria (app/mail/imap_query.py). IMAP dates have no time, so the window is widened
  by a day in SEARCH and applied exactly on INTERNALDATE (the received time, like
  Gmail's internalDate). Non-ASCII text is sent as literals with CHARSET UTF-8.
- `get_thread`: each message is fetched up to MAX_MESSAGE_BYTES (text comes first in
  practically every email; an attachment's name past that point is missed). Body is
  text/plain, falling back to stripped text/html; attachments: file names only. A
  message stored in two folders (sent to yourself) appears once.
- `count_received`: received messages per window (admin usage stats); dates only.

Connecting (`connect`) refuses hosts that resolve to private, loopback or link-local
addresses (the server name is the user's input: no reaching internal services), pins
the vetted address for the connection, and always uses verified TLS (implicit on 993,
STARTTLS on 143); the password never crosses the network in clear.

A rejected login raises ReconnectRequired (the password changed or was revoked); other
failures raise MailboxError. Never logs content, queries, addresses or hosts.
"""

import asyncio
import base64
import hashlib
import imaplib
import ipaddress
import logging
import re
import socket
import ssl
import time
from collections.abc import Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email import message_from_bytes, policy
from email.message import EmailMessage
from email.utils import getaddresses, parsedate_to_datetime
from typing import Literal, Protocol, TypeVar

from app.mail.base import MailboxError, Message, ReconnectRequired, Thread, ThreadSummary
from app.mail.clean import html_to_text
from app.mail.imap_query import Arg, is_ascii, quote, render, to_imap, to_imap_any

logger = logging.getLogger(__name__)

Security = Literal["ssl", "starttls"]
PORTS: dict[Security, int] = {"ssl": 993, "starttls": 143}
TIMEOUT_S = 60
SLOW_MS = 5000
MAX_FOLDERS = 40
MAX_MESSAGE_BYTES = 1_000_000
MAX_THREAD_MESSAGES = 200
FETCH_CHUNK = 200  # UIDs per FETCH command
SNIPPET_CHARS = 200
THREAD_CACHE = 300

SKIPPED_USES = {"\\junk", "\\trash", "\\drafts", "\\noselect", "\\nonexistent", "\\flagged"}
# Folder names (last path segment, lowercased) treated as junk/trash/drafts on servers
# without special-use flags.
SKIPPED_NAMES = {
    "spam",
    "junk",
    "junk e-mail",
    "junk email",
    "bulk",
    "bulk mail",
    "trash",
    "deleted",
    "deleted items",
    "deleted messages",
    "bin",
    "drafts",
    "draft",
    "outbox",
}
SENT_NAMES = {"sent", "sent items", "sent mail", "sent messages", "envoyés", "gesendet"}
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

_LIST_RE = re.compile(rb'^\((?P<flags>[^)]*)\) (?P<delim>"(?:[^"\\]|\\.)*"|NIL) (?P<name>.+)$')
_UID_RE = re.compile(rb"\bUID (\d+)")
_INTERNALDATE_RE = re.compile(rb'INTERNALDATE "([^"]+)"')
_SEQ_RE = re.compile(rb"^\d+ \(")
_MSGID_RE = re.compile(r"<[^<>\s]+>")

T = TypeVar("T")


# ------------------------------------------------------------------ settings


@dataclass(frozen=True)
class ImapLogin:
    """Where and how to sign in to one mailbox (the password is decrypted only here)."""

    host: str
    port: int
    security: Security
    username: str
    password: str
    email: str  # the mailbox address, for `from:me`


class LoginProvider(Protocol):
    async def get(self) -> ImapLogin: ...


class StaticLogin:
    """A fixed login (the connect check, the CLI, tests)."""

    def __init__(self, login: ImapLogin):
        self._login = login

    async def get(self) -> ImapLogin:
        return self._login


class ImapConnectError(MailboxError):
    """Connecting or signing in failed. `code` says why (shown to the user on connect):
    auth_failed, unreachable, tls_failed, blocked_host, starttls_unsupported."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


# ------------------------------------------------------------------ connecting


def _vetted_address(host: str, port: int, allow_private: bool) -> str:
    """The address to connect to: refuses names that resolve to non-public addresses."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as e:
        raise ImapConnectError("unreachable", f"{host} could not be found.") from e
    addresses = [info[4][0] for info in infos]
    if not addresses:
        raise ImapConnectError("unreachable", f"{host} could not be found.")
    if not allow_private:
        for addr in addresses:
            ip = ipaddress.ip_address(addr.split("%", 1)[0])
            if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
                ip = ip.ipv4_mapped
            if not ip.is_global:
                raise ImapConnectError(
                    "blocked_host", f"{host} is not a public mail server address."
                )
    return addresses[0]


class _PinnedIMAP4(imaplib.IMAP4):
    """IMAP4 connecting to an already vetted address (no second DNS lookup)."""

    def __init__(self, host: str, port: int, address: str, timeout: float):
        self._address = address
        super().__init__(host, port, timeout=timeout)

    def _create_socket(self, timeout):
        return socket.create_connection((self._address, self.port), timeout)


class _PinnedIMAP4_SSL(imaplib.IMAP4_SSL):
    def __init__(self, host: str, port: int, address: str, ctx: ssl.SSLContext, timeout: float):
        self._address = address
        super().__init__(host, port, ssl_context=ctx, timeout=timeout)

    def _create_socket(self, timeout):
        sock = socket.create_connection((self._address, self.port), timeout)
        return self.ssl_context.wrap_socket(sock, server_hostname=self.host)


def _login_failure(e: imaplib.IMAP4.error) -> ImapConnectError:
    text = str(e).upper()
    if "UNAVAILABLE" in text or "TEMPORAR" in text or "TRY AGAIN" in text:
        return ImapConnectError("unreachable", "The mail server is busy. Try again later.")
    return ImapConnectError("auth_failed", "The mail server rejected the password.")


def connect(
    login: ImapLogin,
    *,
    allow_private: bool = False,
    ssl_context: ssl.SSLContext | None = None,
    timeout: float = TIMEOUT_S,
) -> imaplib.IMAP4:
    """A signed-in IMAP connection (blocking). Raises ImapConnectError."""
    address = _vetted_address(login.host, login.port, allow_private)
    ctx = ssl_context or ssl.create_default_context()
    try:
        if login.security == "ssl":
            client: imaplib.IMAP4 = _PinnedIMAP4_SSL(login.host, login.port, address, ctx, timeout)
        else:
            client = _PinnedIMAP4(login.host, login.port, address, timeout)
            if "STARTTLS" not in client.capabilities:
                _close(client)
                raise ImapConnectError(
                    "starttls_unsupported",
                    "This server does not offer STARTTLS on that port. Use SSL/TLS (port 993).",
                )
            client.starttls(ctx)
    except ssl.SSLCertVerificationError as e:
        raise ImapConnectError(
            "tls_failed", f"{login.host} did not present a valid TLS certificate."
        ) from e
    except ssl.SSLError as e:
        raise ImapConnectError(
            "tls_failed",
            f"Could not start TLS with {login.host} on port {login.port}. "
            "Check the port and the security setting.",
        ) from e
    except (TimeoutError, OSError, imaplib.IMAP4.error) as e:
        raise ImapConnectError(
            "unreachable", f"Could not reach {login.host} on port {login.port}."
        ) from e
    try:
        creds = f"{login.username}{login.password}"
        if not creds.isascii() and "AUTH=PLAIN" in client.capabilities:
            plain = f"\0{login.username}\0{login.password}".encode()
            client.authenticate("PLAIN", lambda _: plain)
        else:
            client.login(login.username, login.password)
    except imaplib.IMAP4.error as e:
        _close(client)
        raise _login_failure(e) from e
    except UnicodeEncodeError as e:
        _close(client)
        raise ImapConnectError(
            "auth_failed", "This server only accepts passwords in plain ASCII characters."
        ) from e
    except OSError as e:
        _close(client)
        raise ImapConnectError("unreachable", f"{login.host} closed the connection.") from e
    return client


def _close(client: imaplib.IMAP4) -> None:
    try:
        client.logout()
    except (imaplib.IMAP4.error, OSError, AttributeError):
        pass


def check_login(
    login: ImapLogin,
    *,
    allow_private: bool = False,
    ssl_context: ssl.SSLContext | None = None,
    timeout: float = 20,
) -> None:
    """Sign in, open INBOX read-only and sign out (blocking): the connect form's check."""
    client = connect(login, allow_private=allow_private, ssl_context=ssl_context, timeout=timeout)
    try:
        status, _ = client.select("INBOX", readonly=True)
        if status != "OK":
            raise ImapConnectError("unreachable", "Signed in, but the inbox could not be opened.")
    except (imaplib.IMAP4.error, OSError) as e:
        raise ImapConnectError(
            "unreachable", "Signed in, but the inbox could not be opened."
        ) from e
    finally:
        _close(client)


def probe_tls(
    host: str,
    port: int = 993,
    *,
    allow_private: bool = False,
    ssl_context: ssl.SSLContext | None = None,
    timeout: float = 4,
) -> bool:
    """True when `host` answers TLS with a valid certificate on `port` (no sign-in)."""
    try:
        address = _vetted_address(host, port, allow_private)
        ctx = ssl_context or ssl.create_default_context()
        with socket.create_connection((address, port), timeout) as sock:
            with ctx.wrap_socket(sock, server_hostname=host):
                return True
    except (ImapConnectError, OSError):
        return False


# ------------------------------------------------------------------ IMAP helpers


@dataclass(frozen=True)
class Folder:
    name: str  # as the server spells it (modified UTF-7), sent back quoted
    uses: frozenset[str]  # lowercased flags, e.g. {"\\sent"}

    @property
    def short(self) -> str:
        return re.split(r"[./]", self.name)[-1].lower()

    @property
    def sent(self) -> bool:
        return "\\sent" in self.uses or self.short in SENT_NAMES


def parse_list(lines: Iterable[bytes | tuple]) -> list[Folder]:
    """LIST responses → folders (a name sent as a literal arrives as a tuple)."""
    out: list[Folder] = []
    for raw in lines:
        if isinstance(raw, tuple):  # (b'(\\HasNoChildren) "/" {12}', b'Odd "name"')
            head, literal = raw[0], raw[1]
            m = _LIST_RE.match(head.rsplit(b" ", 1)[0] + b" x")
            if not m:
                continue
            name = literal.decode("utf-8", "replace")
        elif isinstance(raw, bytes):
            m = _LIST_RE.match(raw)
            if not m:
                continue
            name = m.group("name").decode("utf-8", "replace").strip()
            if name.startswith('"') and name.endswith('"') and len(name) > 1:
                name = re.sub(r"\\(.)", r"\1", name[1:-1])
        else:
            continue
        flags = frozenset(f.lower() for f in m.group("flags").decode().split())
        out.append(Folder(name=name, uses=flags))
    return out


def searched_folders(folders: list[Folder]) -> list[Folder]:
    """The folders a search covers (see the module docstring)."""
    all_mail = [f for f in folders if "\\all" in f.uses and not (f.uses & SKIPPED_USES)]
    if all_mail:
        return all_mail[:1]
    kept = [f for f in folders if not (f.uses & SKIPPED_USES) and f.short not in SKIPPED_NAMES]

    def rank(f: Folder) -> int:
        if f.name.upper() == "INBOX":
            return 0
        return 1 if f.sent else 2

    return sorted(kept, key=rank)[:MAX_FOLDERS]


def imap_date(value: datetime) -> str:
    d = value.astimezone(UTC)
    return f"{d.day}-{MONTHS[d.month - 1]}-{d.year}"


def _internaldate(meta: bytes) -> datetime | None:
    m = _INTERNALDATE_RE.search(meta)
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1).decode().strip(), "%d-%b-%Y %H:%M:%S %z")
    except ValueError:
        return None


@dataclass
class _Fetched:
    meta: bytes
    literal: bytes | None


def parse_fetch(data: list) -> list[_Fetched]:
    """FETCH responses → one item per message: its attributes and its literal (if any).
    Attributes after the literal arrive in the next element (b' UID 5)')."""
    out: list[_Fetched] = []
    for item in data or []:
        if isinstance(item, tuple):
            out.append(_Fetched(meta=item[0], literal=item[1]))
        elif isinstance(item, bytes):
            if _SEQ_RE.match(item):
                out.append(_Fetched(meta=item, literal=None))
            elif out:
                out[-1].meta += item
    return out


def header(msg: EmailMessage, name: str) -> str:
    """A decoded header, "" when missing or too malformed to read."""
    try:
        return str(msg.get(name) or "")
    except Exception:  # arbitrary mail; email's header parser can raise anything
        return ""


def _ids(value: str) -> list[str]:
    return _MSGID_RE.findall(value)


def own_message_id(msg: EmailMessage) -> str | None:
    own = _ids(header(msg, "Message-ID"))
    return own[0] if own else None


def thread_root(msg: EmailMessage) -> str | None:
    """The root Message-ID of a message's thread (see the module docstring)."""
    refs = _ids(header(msg, "References"))
    if refs:
        return refs[0]
    reply_to = _ids(header(msg, "In-Reply-To"))
    if reply_to:
        return reply_to[0]
    return own_message_id(msg)


def _b64(value: str) -> str:
    return base64.urlsafe_b64encode(value.encode()).decode().rstrip("=")


def _unb64(value: str) -> str:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)).decode()


def root_thread_id(root: str) -> str:
    return "i" + _b64(root)


def single_thread_id(folder: str, uidvalidity: int, uid: int) -> str:
    return "u" + _b64(f"{uidvalidity}\0{uid}\0{folder}")


def _message_id(own: str | None, folder: str, uidvalidity: int, uid: int) -> str:
    key = own or f"{folder}\0{uidvalidity}\0{uid}"
    return "imap-" + hashlib.sha256(key.encode()).hexdigest()[:32]


def _parse(raw: bytes) -> EmailMessage:
    """A message (or just its headers) parsed leniently: defects are noted, not raised."""
    return message_from_bytes(raw, policy=policy.default)  # type: ignore[return-value]


def _text(part) -> str:
    try:
        return str(part.get_content())
    except Exception:  # unknown charset, truncated part...: decode loosely
        try:
            payload = part.get_payload(decode=True) or b""
        except Exception:
            return ""
        return payload.decode("utf-8", "replace") if isinstance(payload, bytes) else ""


def parse_message(msg: EmailMessage, received: datetime | None, message_id: str) -> Message:
    plain: list[str] = []
    htmls: list[str] = []
    files: list[str] = []
    for part in msg.walk():
        try:
            if part.is_multipart():
                continue
            filename = part.get_filename()
            mime = part.get_content_type()
        except Exception:  # a malformed part is skipped, not the message
            continue
        if filename:
            files.append(str(filename))
        elif mime == "text/plain":
            plain.append(_text(part))
        elif mime == "text/html":
            htmls.append(_text(part))
    body = "\n".join(plain).strip() or html_to_text("\n".join(htmls))
    date = received
    if date is None:
        try:
            date = parsedate_to_datetime(header(msg, "Date"))
        except (TypeError, ValueError, IndexError):
            date = None
    if date is not None and date.tzinfo is None:
        date = date.replace(tzinfo=UTC)
    to = [addr for _, addr in getaddresses([header(msg, "To")]) if addr]
    return Message(
        message_id=message_id,
        sender=header(msg, "From"),
        to=to,
        date=(date or datetime.now(UTC)).astimezone(UTC),
        subject=header(msg, "Subject"),
        body=body,
        attachments=files,
    )


class _Literals:
    """imaplib's "literator": each server continuation gets the next chunk (a literal
    followed by the rest of the command up to the next literal's `{size}`)."""

    def __init__(self, chunks: list[bytes]):
        self._chunks = iter(chunks)

    def next(self, _continuation: bytes) -> bytes:
        return next(self._chunks)


def uid_search(client: imaplib.IMAP4, criteria: list[str]) -> list[int]:
    """UID SEARCH with Gmail-translated criteria. Non-ASCII text goes as literals."""
    criteria = criteria or ["ALL"]
    if is_ascii(criteria):
        status, data = client.uid("SEARCH", render(criteria))
    else:
        # `CHARSET UTF-8 <ascii...> {n}` + literal + ` <ascii...> {m}` + literal + ...
        segments: list[bytes] = [b""]
        literals: list[bytes] = []
        for tok in criteria:
            if isinstance(tok, Arg) and not tok.isascii():
                lit = tok.encode()
                segments[-1] += b" {%d}" % len(lit)
                literals.append(lit)
                segments.append(b"")
            else:
                text = quote(tok) if isinstance(tok, Arg) else tok
                segments[-1] += b" " + text.encode()
        segments = [seg.replace(b"( ", b"(").replace(b" )", b")") for seg in segments]
        chunks = [lit + seg for lit, seg in zip(literals, segments[1:], strict=True)]
        client.literal = _Literals(chunks).next  # type: ignore[attr-defined]
        status, data = client.uid("SEARCH", "CHARSET", "UTF-8", segments[0].strip().decode())
    if status != "OK":
        raise MailboxError("the mail server rejected the search")
    return sorted({int(x) for x in b" ".join(d for d in data if d).split()})


def _uid_set(uids: list[int]) -> str:
    return ",".join(str(u) for u in uids)


# ------------------------------------------------------------------ the mailbox


@dataclass
class _Hit:
    root: str | None  # None: no Message-ID, a thread of its own
    folder: str
    uidvalidity: int
    uid: int
    date: datetime


class ImapMailbox:
    def __init__(
        self,
        login: LoginProvider,
        *,
        concurrency: int = 3,
        allow_private: bool = False,
        ssl_context: ssl.SSLContext | None = None,
        connect_fn: Callable[[ImapLogin], imaplib.IMAP4] | None = None,
    ):
        self._login = login
        self._allow_private = allow_private
        self._ssl_context = ssl_context
        self._connect_fn = connect_fn
        self._free: asyncio.Queue = asyncio.Queue()
        self._slots = asyncio.Semaphore(concurrency)
        self._clients: list[imaplib.IMAP4] = []
        self._folders: list[Folder] | None = None
        self._folders_lock = asyncio.Lock()
        self._email: str = ""
        self._root_folders: dict[str, set[str]] = {}  # thread root → folders seen in
        self._threads: dict[str, Thread] = {}

    async def aclose(self) -> None:
        clients, self._clients = self._clients, []
        for client in clients:
            await asyncio.to_thread(_close, client)

    # ------------------------------------------------------------------ connections

    def _open(self, login: ImapLogin) -> imaplib.IMAP4:
        if self._connect_fn is not None:
            return self._connect_fn(login)
        return connect(login, allow_private=self._allow_private, ssl_context=self._ssl_context)

    async def _new_client(self) -> imaplib.IMAP4:
        login = await self._login.get()
        self._email = login.email
        try:
            client = await asyncio.to_thread(self._open, login)
        except ImapConnectError as e:
            if e.code == "auth_failed":
                raise ReconnectRequired("the mail server rejected the password") from e
            raise
        client._demux_selected = None  # type: ignore[attr-defined]
        self._clients.append(client)
        return client

    @asynccontextmanager
    async def _client(self):
        async with self._slots:
            client = self._free.get_nowait() if not self._free.empty() else None
            if client is None:
                client = await self._new_client()
            broken = False
            try:
                yield client
            except (imaplib.IMAP4.abort, OSError):
                broken = True
                raise
            finally:
                if broken:
                    if client in self._clients:
                        self._clients.remove(client)
                    await asyncio.to_thread(_close, client)
                else:
                    self._free.put_nowait(client)

    async def _run(self, fn: Callable[[imaplib.IMAP4], T], label: str) -> T:
        """Run blocking IMAP work on a free connection; one retry on a dropped one."""
        for attempt in range(2):
            started = time.monotonic()
            try:
                async with self._client() as client:
                    return await asyncio.to_thread(fn, client)
            except (imaplib.IMAP4.abort, OSError) as e:
                if attempt == 1:
                    raise MailboxError("the mail server dropped the connection") from e
            except imaplib.IMAP4.error as e:
                raise MailboxError(f"the mail server rejected a command ({label})") from e
            finally:
                ms = int((time.monotonic() - started) * 1000)
                if ms > SLOW_MS:
                    logger.info("slow imap call %s ms=%s", label, ms)
        raise MailboxError("unreachable")  # pragma: no cover

    # ------------------------------------------------------------------ folders

    async def _all_folders(self) -> list[Folder]:
        async with self._folders_lock:
            if self._folders is None:

                def list_folders(client: imaplib.IMAP4) -> list[Folder]:
                    status, lines = client.list()
                    if status != "OK":
                        raise MailboxError("the mail server could not list folders")
                    return parse_list(lines or [])

                folders = await self._run(list_folders, "list")
                if not any(f.name.upper() == "INBOX" for f in folders):
                    folders.insert(0, Folder("INBOX", frozenset()))
                self._folders = folders
        return self._folders

    async def _searched(self) -> list[Folder]:
        return searched_folders(await self._all_folders())

    @staticmethod
    def _examine(client: imaplib.IMAP4, folder: str) -> int | None:
        """Open `folder` read-only; its UIDVALIDITY, or None when it cannot be opened."""
        if getattr(client, "_demux_selected", None) == folder:
            return client._demux_uidvalidity  # type: ignore[attr-defined]
        client._demux_selected = None  # type: ignore[attr-defined]
        try:
            status, _ = client.select(quote(folder), readonly=True)  # EXAMINE
        except UnicodeEncodeError:  # a non-ASCII name the server should have encoded
            return None
        if status != "OK":
            return None
        _, data = client.response("UIDVALIDITY")
        try:
            uidvalidity = int((data or [b"0"])[0] or b"0")
        except ValueError:
            uidvalidity = 0
        client._demux_selected = folder  # type: ignore[attr-defined]
        client._demux_uidvalidity = uidvalidity  # type: ignore[attr-defined]
        return uidvalidity

    # ------------------------------------------------------------------ search

    def _window(self, after: datetime | None, before: datetime | None) -> list[str]:
        out: list[str] = []
        if after:
            out += ["SINCE", imap_date(after - timedelta(days=1))]
        if before:
            out += ["BEFORE", imap_date(before + timedelta(days=1))]
        return out

    async def _hits(
        self,
        criteria: list[str],
        max_results: int,
        after: datetime | None,
        before: datetime | None,
        folders: list[Folder] | None = None,
    ) -> list[_Hit]:
        """Matching messages in every searched folder, newest UIDs first."""
        folders = folders if folders is not None else await self._searched()
        window = self._window(after, before)
        full = (criteria + window) if criteria else (window or ["ALL"])
        per_folder = min(max(max_results * 4, 100), 2000)

        def one(folder: Folder) -> Callable[[imaplib.IMAP4], list[_Hit]]:
            def run(client: imaplib.IMAP4) -> list[_Hit]:
                uidvalidity = self._examine(client, folder.name)
                if uidvalidity is None:
                    return []
                uids = uid_search(client, full)[-per_folder:]
                hits: list[_Hit] = []
                for start in range(0, len(uids), FETCH_CHUNK):
                    chunk = uids[start : start + FETCH_CHUNK]
                    status, data = client.uid(
                        "FETCH",
                        _uid_set(chunk),
                        "(UID INTERNALDATE BODY.PEEK[HEADER.FIELDS "
                        "(MESSAGE-ID REFERENCES IN-REPLY-TO)])",
                    )
                    if status != "OK":
                        continue
                    for item in parse_fetch(data):
                        uid = _UID_RE.search(item.meta)
                        date = _internaldate(item.meta)
                        if not uid or date is None:
                            continue
                        if (after and date < after) or (before and date >= before):
                            continue
                        root = thread_root(_parse(item.literal or b""))
                        hits.append(_Hit(root, folder.name, uidvalidity, int(uid.group(1)), date))
                return hits

            return run

        found = await asyncio.gather(*(self._run(one(f), "search") for f in folders))
        return [h for group in found for h in group]

    async def _thread_ids(
        self,
        criteria: list[str],
        max_results: int,
        after: datetime | None,
        before: datetime | None,
    ) -> list[str]:
        hits = await self._hits(criteria, max_results, after, before)
        newest: dict[str, datetime] = {}
        for h in hits:
            tid = (
                root_thread_id(h.root)
                if h.root
                else single_thread_id(h.folder, h.uidvalidity, h.uid)
            )
            if h.root:
                self._root_folders.setdefault(h.root, set()).add(h.folder)
            if tid not in newest or h.date > newest[tid]:
                newest[tid] = h.date
        ranked = sorted(newest, key=lambda t: newest[t], reverse=True)
        return ranked[:max_results]

    async def _me(self) -> str:
        if not self._email:
            self._email = (await self._login.get()).email
        return self._email

    async def search(
        self,
        query: str,
        max_results: int = 25,
        after: datetime | None = None,
        before: datetime | None = None,
    ) -> list[ThreadSummary]:
        ids = await self.search_ids(query, max_results, after, before)
        summaries = await asyncio.gather(*(self._summary(t) for t in ids))
        return [s for s in summaries if s is not None]

    async def search_ids(
        self,
        query: str,
        max_results: int = 25,
        after: datetime | None = None,
        before: datetime | None = None,
    ) -> list[str]:
        """Thread ids (newest first), without fetching the threads."""
        criteria = to_imap(query, me=await self._me())
        return await self._thread_ids(criteria, max_results, after, before)

    async def search_ids_any(
        self,
        queries: list[str],
        max_results: int = 25,
        after: datetime | None = None,
    ) -> list[str]:
        """Threads matching any of `queries`, newest first, in one search per folder."""
        criteria = to_imap_any(queries, me=await self._me())
        return await self._thread_ids(criteria, max_results, after, None)

    async def count_received(self, after: datetime, before: datetime, cap: int = 20_000) -> int:
        """Messages received in [after, before), sent mail excluded. Dates only."""
        # An All Mail folder (the only one searched when present) also holds sent mail.
        folders = [f for f in await self._searched() if not f.sent]
        hits = await self._hits([], cap, after, before, folders)
        return min(len(hits), cap)

    # ------------------------------------------------------------------ threads

    async def _summary(self, thread_id: str) -> ThreadSummary | None:
        try:
            thread = await self.get_thread(thread_id)
        except MailboxError as e:
            if isinstance(e, ReconnectRequired):
                raise
            return None
        if not thread.messages:
            return None
        senders: list[str] = []
        for m in thread.messages:
            if m.sender and m.sender not in senders:
                senders.append(m.sender)
        last = thread.messages[-1]
        return ThreadSummary(
            thread_id=thread_id,
            subject=thread.messages[0].subject,
            senders=senders[:5],
            last_date=last.date,
            message_count=len(thread.messages),
            snippet=" ".join(last.body.split())[:SNIPPET_CHARS],
        )

    async def get_thread(self, thread_id: str) -> Thread:
        cached = self._threads.get(thread_id)
        if cached is not None:
            return cached
        try:
            kind, payload = thread_id[0], _unb64(thread_id[1:])
        except (IndexError, ValueError, UnicodeDecodeError) as e:
            raise MailboxError("not found") from e
        if kind == "u":
            raw_validity, raw_uid, folder = payload.split("\0", 2)
            messages = await self._fetch_single(folder, int(raw_validity), int(raw_uid))
        elif kind == "i":
            messages = await self._fetch_root(payload)
        else:
            raise MailboxError("not found")
        if not messages:
            raise MailboxError("not found")
        messages.sort(key=lambda m: m.date)
        thread = Thread(thread_id=thread_id, messages=messages)
        if len(self._threads) >= THREAD_CACHE:
            self._threads.pop(next(iter(self._threads)))
        self._threads[thread_id] = thread
        return thread

    @staticmethod
    def _fetch_bodies(
        client: imaplib.IMAP4, folder: str, uidvalidity: int, uids: list[int]
    ) -> list[tuple[str | None, str | None, Message]]:
        """(root, Message-ID header, message) for each UID in the open folder."""
        out = []
        for start in range(0, len(uids), FETCH_CHUNK):
            chunk = uids[start : start + FETCH_CHUNK]
            status, data = client.uid(
                "FETCH", _uid_set(chunk), f"(UID INTERNALDATE BODY.PEEK[]<0.{MAX_MESSAGE_BYTES}>)"
            )
            if status != "OK":
                continue
            for item in parse_fetch(data):
                uid = _UID_RE.search(item.meta)
                if not uid or item.literal is None:
                    continue
                msg = _parse(item.literal)
                own_id = own_message_id(msg)
                mid = _message_id(own_id, folder, uidvalidity, int(uid.group(1)))
                message = parse_message(msg, _internaldate(item.meta), mid)
                out.append((thread_root(msg), own_id, message))
        return out

    async def _fetch_single(self, folder: str, uidvalidity: int, uid: int) -> list[Message]:
        def run(client: imaplib.IMAP4) -> list[Message]:
            if self._examine(client, folder) != uidvalidity:
                return []  # the folder was rebuilt: its UIDs mean other messages now
            return [m for _, _, m in self._fetch_bodies(client, folder, uidvalidity, [uid])]

        return await self._run(run, "thread")

    async def _fetch_root(self, root: str) -> list[Message]:
        searched = await self._searched()
        seen_in = self._root_folders.get(root)
        if seen_in:  # where search found it, plus INBOX and Sent (the user's replies)
            folders = [f for f in searched if f.name in seen_in or f.sent or f.name == "INBOX"]
        else:
            folders = searched
        criteria = [
            "OR",
            "HEADER",
            "Message-ID",
            Arg(root),
            "OR",
            "HEADER",
            "References",
            Arg(root),
            "HEADER",
            "In-Reply-To",
            Arg(root),
        ]

        def one(folder: Folder) -> Callable[[imaplib.IMAP4], list]:
            def run(client: imaplib.IMAP4) -> list:
                uidvalidity = self._examine(client, folder.name)
                if uidvalidity is None:
                    return []
                uids = uid_search(client, criteria)[-MAX_THREAD_MESSAGES:]
                return self._fetch_bodies(client, folder.name, uidvalidity, uids)

            return run

        found = await asyncio.gather(*(self._run(one(f), "thread") for f in folders))
        messages: list[Message] = []
        seen: set[str] = set()
        for group in found:
            for msg_root, own_id, message in group:
                # A message only belongs to the thread its own root names (a reply that
                # merely mentions this root further down its References belongs elsewhere).
                if msg_root != root:
                    continue
                key = own_id or message.message_id
                if key in seen:
                    continue
                seen.add(key)
                messages.append(message)
        return messages[:MAX_THREAD_MESSAGES]
