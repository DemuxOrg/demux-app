"""Finding an address's IMAP server: presets, MX, autoconfig, ISPDB, SRV, probe.

DNS and HTTP are replaced in every test (`net`), so nothing leaves the machine.
"""

import socket

import pytest

from app.mail import discovery, imap
from app.mail.discovery import parse_config, registrable
from app.mail.imap_presets import MICROSOFT_365, preset_for_mx
from app.models.connection import MailProvider

ISPDB_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<clientConfig version="1.1">
  <emailProvider id="example-isp.net">
    <domain>example-isp.net</domain>
    <displayName>Example ISP Mail</displayName>
    <shortDisplayName>Example ISP</shortDisplayName>
    <incomingServer type="pop3">
      <hostname>pop.example-isp.net</hostname><port>995</port><socketType>SSL</socketType>
    </incomingServer>
    <incomingServer type="imap">
      <hostname>imap.%EMAILDOMAIN%</hostname><port>143</port><socketType>STARTTLS</socketType>
      <username>%EMAILADDRESS%</username>
    </incomingServer>
    <incomingServer type="imap">
      <hostname>mail.example-isp.net</hostname><port>993</port><socketType>SSL</socketType>
      <username>%EMAILLOCALPART%</username>
    </incomingServer>
  </emailProvider>
</clientConfig>"""


class Net:
    """Canned DNS and HTTP answers; records what was asked."""

    def __init__(self):
        self.mx: list[str] = []
        self.exists = True
        self.srv: dict[str, tuple[str, int]] = {}
        self.autoconfig: dict[str, bytes] = {}
        self.ispdb: dict[str, bytes] = {}
        self.tls: set[str] = set()
        self.asked: list[str] = []

    async def mx_hosts(self, domain):
        self.asked.append(f"mx {domain}")
        return list(self.mx), self.exists

    async def srv_target(self, name):
        self.asked.append(f"srv {name}")
        return self.srv.get(name)

    async def fetch_autoconfig(self, domain, **_):
        self.asked.append(f"autoconfig {domain}")
        return self.autoconfig.get(domain)

    async def fetch_ispdb(self, domain):
        self.asked.append(f"ispdb {domain}")
        return self.ispdb.get(domain)

    def probe_tls(self, host, port=993, **_):
        self.asked.append(f"probe {host}")
        return host in self.tls


@pytest.fixture
def net(monkeypatch) -> Net:
    n = Net()
    for name in ("mx_hosts", "srv_target", "fetch_autoconfig", "fetch_ispdb"):
        monkeypatch.setattr(discovery, name, getattr(n, name))
    monkeypatch.setattr(imap, "probe_tls", n.probe_tls)
    return n


# ------------------------------------------------------------------ the chain


async def test_known_provider_needs_no_network(net):
    found = await discovery.discover("jo@yahoo.com")
    assert (found.source, found.preset.host, found.preset.login) == (
        "preset",
        "imap.mail.yahoo.com",
        "app_password",
    )
    assert net.asked == []


async def test_google_workspace_is_recognised_by_mx(net):
    net.mx = ["smtp.google.com"]
    found = await discovery.discover("jihad@usedemux.com")
    assert found.source == "mx"
    assert found.preset.name == "Google Workspace"
    assert found.preset.oauth is MailProvider.GMAIL


@pytest.mark.parametrize(
    ("mx", "name", "host"),
    [
        ("usedemux-com.mail.protection.outlook.com", "Microsoft 365", "outlook.office365.com"),
        ("usedemux-com.l-v1.mx.microsoft", "Microsoft 365", "outlook.office365.com"),
        ("mx.zoho.eu", "Zoho Mail", "imappro.zoho.eu"),
        ("mx1.privateemail.com", "Namecheap Private Email", "mail.privateemail.com"),
        ("route1.mx.cloudflare.net", "Cloudflare Email Routing", None),
    ],
)
async def test_hosted_domains_by_mx(net, mx, name, host):
    net.mx = [mx]
    found = await discovery.discover("me@acme.io")
    assert (found.source, found.preset.name, found.preset.host) == ("mx", name, host)


async def test_the_providers_own_config_comes_next(net):
    net.mx = ["mx.unknown-host.net"]
    net.autoconfig["acme.io"] = ISPDB_XML
    net.ispdb["acme.io"] = b"<clientConfig/>"
    found = await discovery.discover("me@acme.io")
    assert found.source == "autoconfig"
    assert (found.preset.host, found.preset.port, found.preset.security) == (
        "mail.example-isp.net",
        993,
        "ssl",
    )
    assert found.username == "me"  # %EMAILLOCALPART%
    assert found.preset.name == "Example ISP"


async def test_ispdb_for_the_domain_then_for_the_mx_domain(net):
    net.mx = ["mx2.mail.example-isp.net"]
    net.ispdb["example-isp.net"] = ISPDB_XML
    found = await discovery.discover("me@acme.io")
    assert found.source == "ispdb" and found.preset.host == "mail.example-isp.net"
    assert "ispdb acme.io" in net.asked and "ispdb example-isp.net" in net.asked


async def test_srv_records(net):
    net.srv["_imap._tcp.acme.io"] = ("mail.acme-hosting.com", 143)
    found = await discovery.discover("me@acme.io")
    assert (found.source, found.preset.host, found.preset.security) == (
        "srv",
        "mail.acme-hosting.com",
        "starttls",
    )
    net.srv["_imaps._tcp.acme.io"] = ("imaps.acme-hosting.com", 993)
    found = await discovery.discover("me@acme.io")
    assert (found.preset.host, found.preset.security) == ("imaps.acme-hosting.com", "ssl")


async def test_probe_tries_imap_mail_and_the_mx_hosts(net):
    net.mx = ["mx.acme.io"]
    net.tls = {"mx.acme.io"}
    found = await discovery.discover("me@acme.io")
    assert (found.source, found.preset.host, found.verified) == ("probe", "mx.acme.io", True)
    # Probed in parallel; the first in this order that answers wins.
    assert sorted(a for a in net.asked if a.startswith("probe")) == [
        "probe imap.acme.io",
        "probe mail.acme.io",
        "probe mx.acme.io",
    ]


async def test_nothing_found_is_an_unverified_guess(net):
    found = await discovery.discover("me@acme.io")
    assert (found.source, found.preset.host, found.verified) == ("guess", "imap.acme.io", False)
    assert found.preset.note is None


async def test_a_domain_that_does_not_exist_says_so(net):
    net.exists = False
    found = await discovery.discover("me@acmme.io")
    assert found.source == "guess" and "acmme.io" in found.preset.note
    assert not any(a.startswith("probe") for a in net.asked)


async def test_lookups_run_at_once():
    import asyncio
    import time

    async def slow(*a, **k):
        await asyncio.sleep(0.2)
        return None

    async def slow_mx(domain):
        await asyncio.sleep(0.2)
        return [], True

    mp = pytest.MonkeyPatch()
    try:
        mp.setattr(discovery, "mx_hosts", slow_mx)
        for name in ("srv_target", "fetch_autoconfig", "fetch_ispdb"):
            mp.setattr(discovery, name, slow)
        mp.setattr(imap, "probe_tls", lambda *a, **k: False)
        started = time.monotonic()
        await discovery.discover("me@acme.io")
        assert time.monotonic() - started < 0.5
    finally:
        mp.undo()


# ------------------------------------------------------------------ parsing


def test_parse_config_prefers_tls_and_fills_placeholders():
    preset, username = parse_config(ISPDB_XML, "me@acme.io")
    assert (preset.host, preset.port, preset.security, username) == (
        "mail.example-isp.net",
        993,
        "ssl",
        "me",
    )
    only_starttls = ISPDB_XML.replace(
        b"<socketType>SSL</socketType>\n      <username>%EMAILLOCALPART%",
        b"<socketType>plain</socketType>\n      <username>%EMAILLOCALPART%",
    )
    preset, username = parse_config(only_starttls, "me@acme.io")
    assert (preset.host, preset.security, username) == ("imap.acme.io", "starttls", "me@acme.io")


@pytest.mark.parametrize(
    "xml",
    [
        b"not xml",
        b"<clientConfig/>",
        b'<!DOCTYPE x [<!ENTITY a "aaaa">]><clientConfig/>',
        # Cleartext only: never used.
        b'<clientConfig><emailProvider><incomingServer type="imap"><hostname>imap.a.com</hostname><port>143</port><socketType>plain</socketType></incomingServer></emailProvider></clientConfig>',
        # Not a hostname, or not an IMAP port.
        b'<clientConfig><emailProvider><incomingServer type="imap"><hostname>127.0.0.1</hostname><port>993</port><socketType>SSL</socketType></incomingServer></emailProvider></clientConfig>',
        b'<clientConfig><emailProvider><incomingServer type="imap"><hostname>imap.a.com</hostname><port>8993</port><socketType>SSL</socketType></incomingServer></emailProvider></clientConfig>',
    ],
)
def test_parse_config_refuses(xml):
    assert parse_config(xml, "me@acme.io") is None


def test_mx_suffixes_match_whole_labels():
    assert preset_for_mx("ASPMX.L.GOOGLE.COM.").name == "Google Workspace"
    assert preset_for_mx("x.mail.protection.outlook.com") is MICROSOFT_365
    assert preset_for_mx("mx.notgoogle.com") is None
    assert preset_for_mx("google.com.evil.net") is None


def test_registrable_domain():
    assert registrable("mx1.mail.example-isp.net") == "example-isp.net"
    assert registrable("mx.example.co.uk") == "example.co.uk"
    assert registrable("example.com") == "example.com"


# ------------------------------------------------------------------ the pinned fetch


async def test_autoconfig_is_never_fetched_from_a_private_address(monkeypatch):
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", 443))],
    )
    assert await discovery.fetch_autoconfig("acme.io") is None
