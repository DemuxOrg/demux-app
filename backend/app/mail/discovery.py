"""Finding an address's IMAP server, the way mail clients do it (Thunderbird's order).

`discover(email)` tries, and returns the first answer:

1. **Known providers** by the address's domain (`imap_presets.PRESETS`: gmail.com,
   yahoo.com, ...). No network.
2. **MX records** of the domain against known hosts (`imap_presets.MX_PRESETS`): this is
   how a company domain on Google Workspace or Microsoft 365 is recognised (their own
   buttons, no password), or one hosted by Zoho, Namecheap, Titan, ...; forwarding
   services (Cloudflare Email Routing, ImprovMX) have no mailbox to read.
3. **The provider's own config** (`https://autoconfig.<domain>/mail/config-v1.1.xml`,
   then `https://<domain>/.well-known/autoconfig/mail/config-v1.1.xml`): what hosting
   companies publish for mail clients. The domain is user input, so the request only
   goes to a vetted public address (pinned, TLS checked against the name, no
   redirects), like the IMAP connection itself. The address is never sent.
4. **Mozilla's ISPDB** (`autoconfig.thunderbird.net`), the shared database Thunderbird
   uses: first for the domain, then for the MX host's own domain (a small ISP's mail
   servers). Only the domain is sent.
5. **SRV records** (RFC 6186): `_imaps._tcp.<domain>` (TLS), `_imap._tcp.<domain>`
   (STARTTLS).
6. **A probe**: `imap.<domain>`, `mail.<domain>` and the MX hosts, checked for TLS with
   a valid certificate on 993. Otherwise `imap.<domain>` unverified: the form asks the
   user to check it. A domain that does not exist at all gets a note to check the address.

Steps 2 to 5 run at once; each lookup gives up after a few seconds. Never logs the
address, the domain or a host: the caller logs which step answered.
"""

import asyncio
import ipaddress
import re
import ssl
import xml.etree.ElementTree as ET
from dataclasses import dataclass, replace
from typing import Literal
from urllib.parse import quote

import dns.asyncresolver
import dns.exception
import dns.resolver
import httpx

from app.mail import imap
from app.mail.imap_presets import Preset, domain_of, preset_for, preset_for_mx

ISPDB_URL = "https://autoconfig.thunderbird.net/v1.1/"
AUTOCONFIG_PATHS = (
    ("autoconfig.{domain}", "/mail/config-v1.1.xml"),
    ("{domain}", "/.well-known/autoconfig/mail/config-v1.1.xml"),
)
DNS_TIMEOUT_S = 3.0
HTTP_TIMEOUT_S = 4.0
MAX_CONFIG_BYTES = 200_000
IMAP_PORTS = {993, 143}
_HOSTNAME = re.compile(
    r"^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9]$"
)
# Second-level labels under which a registrable domain has three labels (example.co.uk).
_SECOND_LEVEL = {"co", "com", "net", "org", "ac", "gov", "edu", "ne", "or"}

Source = Literal["preset", "mx", "autoconfig", "ispdb", "srv", "probe", "guess"]


@dataclass(frozen=True)
class Found:
    source: Source  # which step answered
    preset: Preset  # the server (host None: no IMAP to use) and what the login needs
    username: str  # the login name the config asks for (usually the address)
    verified: bool  # False: only a guess, the user should check it


# ------------------------------------------------------------------ DNS


async def mx_hosts(domain: str) -> tuple[list[str], bool]:
    """The domain's MX hosts, most preferred first, and whether the domain exists."""
    try:
        answer = await dns.asyncresolver.resolve(domain, "MX", lifetime=DNS_TIMEOUT_S)
    except dns.resolver.NXDOMAIN:
        return [], False
    except (dns.exception.DNSException, OSError):
        return [], True
    records = sorted(answer, key=lambda r: r.preference)
    hosts = [str(r.exchange).rstrip(".").lower() for r in records]
    return [h for h in hosts if h], True


async def srv_target(name: str) -> tuple[str, int] | None:
    """The best target of an SRV record, or None (none, or "." for "no service")."""
    try:
        answer = await dns.asyncresolver.resolve(name, "SRV", lifetime=DNS_TIMEOUT_S)
    except (dns.exception.DNSException, OSError):
        return None
    for r in sorted(answer, key=lambda r: (r.priority, -r.weight)):
        target = str(r.target).rstrip(".").lower()
        if target and target != ".":
            return target, int(r.port)
    return None


def registrable(host: str) -> str:
    """The domain a host belongs to: mx1.mail.example.co.uk → example.co.uk."""
    labels = host.lower().rstrip(".").split(".")
    if len(labels) >= 3 and labels[-2] in _SECOND_LEVEL and len(labels[-1]) == 2:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


# ------------------------------------------------------------------ config files


async def _read_capped(resp: httpx.Response) -> bytes | None:
    body = b""
    async for chunk in resp.aiter_bytes():
        body += chunk
        if len(body) > MAX_CONFIG_BYTES:
            return None
    return body


async def fetch_ispdb(domain: str) -> bytes | None:
    """Mozilla's entry for a domain (only the domain is sent), or None."""
    try:
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT_S, follow_redirects=False) as client:
            async with client.stream("GET", ISPDB_URL + quote(domain, safe="")) as resp:
                return await _read_capped(resp) if resp.status_code == 200 else None
    except httpx.HTTPError:
        return None


async def _get_pinned(
    host: str, path: str, allow_private: bool, ssl_context: ssl.SSLContext | None
) -> bytes | None:
    """GET https://<host><path>, connecting only to a vetted public address of `host`."""
    try:
        address = await asyncio.to_thread(imap.vetted_address, host, 443, allow_private)
    except imap.ImapConnectError:
        return None
    netloc = (
        f"[{address}]"
        if isinstance(ipaddress.ip_address(address), ipaddress.IPv6Address)
        else address
    )
    try:
        async with httpx.AsyncClient(
            timeout=HTTP_TIMEOUT_S,
            verify=ssl_context or ssl.create_default_context(),
            trust_env=False,  # straight to the vetted address, never through a proxy
            follow_redirects=False,
        ) as client:
            async with client.stream(
                "GET",
                f"https://{netloc}{path}",
                headers={"Host": host, "Accept": "application/xml, text/xml"},
                extensions={"sni_hostname": host},  # TLS is checked against the name
            ) as resp:
                return await _read_capped(resp) if resp.status_code == 200 else None
    except httpx.HTTPError:
        return None


async def fetch_autoconfig(
    domain: str, *, allow_private: bool = False, ssl_context: ssl.SSLContext | None = None
) -> bytes | None:
    """The provider's own config file for this domain, if it publishes one."""
    for host, path in AUTOCONFIG_PATHS:
        body = await _get_pinned(host.format(domain=domain), path, allow_private, ssl_context)
        if body:
            return body
    return None


def parse_config(xml: bytes, email: str) -> tuple[Preset, str] | None:
    """The IMAP server of a Thunderbird autoconfig file (ISPDB or the provider's own):
    TLS preferred, then STARTTLS; a server without either is ignored (no password ever
    goes in clear). Returns the server and the username it asks for."""
    if b"<!DOCTYPE" in xml or b"<!ENTITY" in xml:  # no entity tricks
        return None
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return None
    provider = root.find("emailProvider")
    if provider is None:
        return None
    local, _, domain = email.partition("@")

    def fill(value: str) -> str:
        return (
            value.replace("%EMAILADDRESS%", email)
            .replace("%EMAILLOCALPART%", local)
            .replace("%EMAILDOMAIN%", domain.lower())
        )

    choices: list[tuple[int, Preset, str]] = []
    for server in provider.findall("incomingServer"):
        if server.get("type") != "imap":
            continue
        host = fill(server.findtext("hostname") or "").strip().lower().rstrip(".")
        socket_type = (server.findtext("socketType") or "").strip().upper()
        try:
            port = int(server.findtext("port") or "0")
        except ValueError:
            continue
        if not _HOSTNAME.match(host) or port not in IMAP_PORTS:
            continue
        if socket_type == "SSL":
            security, rank = "ssl", 0
        elif socket_type == "STARTTLS":
            security, rank = "starttls", 1
        else:
            continue
        username = fill(server.findtext("username") or "%EMAILADDRESS%").strip() or email
        name = (
            provider.findtext("shortDisplayName") or provider.findtext("displayName") or ""
        ).strip()
        preset = Preset(name or domain, host, "password", port=port, security=security)
        choices.append((rank, preset, username))
    if not choices:
        return None
    _, preset, username = min(choices, key=lambda c: c[0])
    return preset, username


# ------------------------------------------------------------------ the chain


async def discover(
    email: str, *, allow_private: bool = False, ssl_context: ssl.SSLContext | None = None
) -> Found:
    """The IMAP server for `email` (see the module docstring)."""
    preset = preset_for(email)
    if preset is not None:
        return Found("preset", preset, email, True)
    domain = domain_of(email)
    (mx, exists), imaps, imap_plain, auto, ispdb = await asyncio.gather(
        mx_hosts(domain),
        srv_target(f"_imaps._tcp.{domain}"),
        srv_target(f"_imap._tcp.{domain}"),
        fetch_autoconfig(domain, allow_private=allow_private, ssl_context=ssl_context),
        fetch_ispdb(domain),
    )
    for host in mx:
        known = preset_for_mx(host)
        if known is not None:
            return Found("mx", known, email, True)
    for body, source in ((auto, "autoconfig"), (ispdb, "ispdb")):
        parsed = parse_config(body, email) if body else None
        if parsed:
            return Found(source, parsed[0], parsed[1], True)  # type: ignore[arg-type]
    bases = list(dict.fromkeys(registrable(h) for h in mx if registrable(h) != domain))
    for base in bases[:2]:
        body = await fetch_ispdb(base)
        parsed = parse_config(body, email) if body else None
        if parsed:
            return Found("ispdb", parsed[0], parsed[1], True)
    for target, security in ((imaps, "ssl"), (imap_plain, "starttls")):
        if target and _HOSTNAME.match(target[0]) and target[1] in IMAP_PORTS:
            srv = Preset(domain, target[0], "password", port=target[1], security=security)
            return Found("srv", srv, email, True)
    guess = Preset(domain, f"imap.{domain}", "password")
    if not exists:
        # Said softly: a resolver that answers "no such domain" for everything (a sandbox,
        # a broken DNS setup) must not stop someone whose server they know.
        note = (
            f"We couldn't find any mail server for {domain}. "
            "Check the email address, or enter the server below."
        )
        return Found("guess", replace(guess, note=note), email, False)
    candidates = list(dict.fromkeys([f"imap.{domain}", f"mail.{domain}", *mx[:2]]))
    answers = await asyncio.gather(
        *(
            asyncio.to_thread(
                imap.probe_tls, host, allow_private=allow_private, ssl_context=ssl_context
            )
            for host in candidates
        )
    )
    found = next((h for h, ok in zip(candidates, answers, strict=True) if ok), None)
    if found:
        return Found("probe", replace(guess, host=found), email, True)
    return Found("guess", guess, email, False)
