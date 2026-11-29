"""IMAP settings of well-known providers: by email domain, and by MX host for custom
domains (app/mail/discovery.py looks these up first, like mail clients' built-in lists).

Signing in to IMAP takes a password, but many large providers refuse the account
password over IMAP: they want an *app password* (a separate password generated in the
account's security settings), or OAuth only. The preset says which, so the form asks
for the right thing before the first attempt fails:

- `password`: the account password works (IMAP may need enabling in the settings).
- `app_password`: generate an app password (two-step verification is usually needed).
- `oauth`: password sign-in is off for IMAP: use the provider's own button instead.
- `unsupported`: no IMAP from a server (Proton only offers it through its Bridge app
  on the user's computer; Tuta has none).

`MX_PRESETS` recognises where a custom domain's mail is hosted from its MX records:
Google Workspace and Microsoft 365 (their own buttons), hosts with a fixed IMAP server
(Zoho, Namecheap, Titan, ...), and forwarding services that hold no mailbox at all.
"""

from dataclasses import dataclass
from typing import Literal

from app.models.connection import MailProvider

Login = Literal["password", "app_password", "oauth", "unsupported"]


@dataclass(frozen=True)
class Preset:
    name: str  # what the form calls the provider, e.g. "Yahoo Mail"
    host: str | None
    login: Login
    port: int = 993
    security: Literal["ssl", "starttls"] = "ssl"
    help_url: str | None = None  # where to create an app password / enable IMAP
    note: str | None = None
    oauth: MailProvider | None = None  # the provider button that also reads this inbox


GMAIL = Preset(
    "Gmail",
    "imap.gmail.com",
    "app_password",
    help_url="https://myaccount.google.com/apppasswords",
    note="Gmail only accepts an app password over IMAP (it needs 2-Step Verification).",
    oauth=MailProvider.GMAIL,
)
OUTLOOK = Preset(
    "Outlook",
    "outlook.office365.com",
    "oauth",
    note="Microsoft no longer accepts passwords over IMAP.",
    oauth=MailProvider.OUTLOOK,
)
YAHOO = Preset(
    "Yahoo Mail",
    "imap.mail.yahoo.com",
    "app_password",
    help_url="https://login.yahoo.com/account/security",
    note="Yahoo needs an app password: Account security > Generate app password.",
)
AOL = Preset(
    "AOL Mail",
    "imap.aol.com",
    "app_password",
    help_url="https://login.aol.com/account/security",
    note="AOL needs an app password: Account security > Generate app password.",
)
ICLOUD = Preset(
    "iCloud Mail",
    "imap.mail.me.com",
    "app_password",
    help_url="https://account.apple.com",
    note="iCloud needs an app-specific password: Sign-In and Security > App-Specific Passwords.",
)
FASTMAIL = Preset(
    "Fastmail",
    "imap.fastmail.com",
    "app_password",
    note="Fastmail needs an app password (Settings > Privacy & Security).",
)
ZOHO = Preset(
    "Zoho Mail",
    "imap.zoho.com",
    "password",
    note="Turn on IMAP access in Zoho Mail's settings. With two-factor sign-in, use an "
    "app-specific password.",
)
GMX_COM = Preset(
    "GMX", "imap.gmx.com", "password", note="IMAP may need enabling in GMX's settings."
)
GMX = Preset("GMX", "imap.gmx.net", "password", note="Turn on IMAP access in GMX's settings.")
WEB_DE = Preset(
    "WEB.DE", "imap.web.de", "password", note="Turn on IMAP access in WEB.DE's settings."
)
YANDEX = Preset(
    "Yandex Mail",
    "imap.yandex.com",
    "app_password",
    note="Yandex needs an app password for mail clients (Yandex ID > Security).",
)
MAILRU = Preset(
    "Mail.ru",
    "imap.mail.ru",
    "app_password",
    note="Mail.ru needs a password for external apps (Settings > Security).",
)
PROTON = Preset(
    "Proton Mail",
    None,
    "unsupported",
    note="Proton Mail only offers IMAP through Proton Mail Bridge on your computer, which "
    "Demux cannot reach.",
)
TUTA = Preset("Tuta", None, "unsupported", note="Tuta does not offer IMAP.")

PRESETS: dict[str, Preset] = {
    **dict.fromkeys(("gmail.com", "googlemail.com"), GMAIL),
    **dict.fromkeys(
        (
            "outlook.com",
            "hotmail.com",
            "live.com",
            "msn.com",
            "outlook.fr",
            "hotmail.fr",
            "live.fr",
            "hotmail.co.uk",
            "live.co.uk",
            "outlook.de",
            "hotmail.de",
            "outlook.es",
            "hotmail.es",
            "outlook.it",
            "hotmail.it",
        ),
        OUTLOOK,
    ),
    **dict.fromkeys(
        (
            "yahoo.com",
            "ymail.com",
            "rocketmail.com",
            "yahoo.fr",
            "yahoo.co.uk",
            "yahoo.de",
            "yahoo.es",
            "yahoo.it",
            "yahoo.ca",
            "yahoo.com.br",
            "yahoo.co.jp",
            "yahoo.co.in",
        ),
        YAHOO,
    ),
    **dict.fromkeys(("aol.com", "aim.com"), AOL),
    **dict.fromkeys(("icloud.com", "me.com", "mac.com"), ICLOUD),
    **dict.fromkeys(("fastmail.com", "fastmail.fm"), FASTMAIL),
    **dict.fromkeys(("zoho.com", "zohomail.com"), ZOHO),
    "gmx.com": GMX_COM,
    **dict.fromkeys(("gmx.net", "gmx.de", "gmx.at", "gmx.ch", "gmx.fr"), GMX),
    "web.de": WEB_DE,
    **dict.fromkeys(("yandex.com", "yandex.ru", "ya.ru"), YANDEX),
    **dict.fromkeys(("mail.ru", "inbox.ru", "list.ru", "bk.ru"), MAILRU),
    **dict.fromkeys(("proton.me", "protonmail.com", "protonmail.ch", "pm.me"), PROTON),
    **dict.fromkeys(("tuta.com", "tutanota.com", "tutanota.de", "tutamail.com", "tuta.io"), TUTA),
}


# ------------------------------------------------------------------ by MX host

GOOGLE_WORKSPACE = Preset(
    "Google Workspace",
    "imap.gmail.com",
    "app_password",
    help_url="https://myaccount.google.com/apppasswords",
    note="Google only accepts an app password over IMAP (it needs 2-Step Verification).",
    oauth=MailProvider.GMAIL,
)
MICROSOFT_365 = Preset(
    "Microsoft 365",
    "outlook.office365.com",
    "oauth",
    note="Microsoft 365 no longer accepts passwords over IMAP.",
    oauth=MailProvider.OUTLOOK,
)
_ZOHO_NOTE = (
    "Turn on IMAP access in Zoho Mail's settings. With two-factor sign-in, use an "
    "app-specific password."
)
FORWARDING_NOTE = (
    "Mail for this domain is forwarded to another inbox, so there is no mailbox to read "
    "here. Connect the inbox it is forwarded to."
)


def _host(name: str, host: str, login: Login = "password", note: str | None = None) -> Preset:
    return Preset(name, host, login, note=note)


# (MX host suffix, preset), matched on whole labels: `aspmx.l.google.com` is Google,
# `notgoogle.com` is not.
MX_PRESETS: list[tuple[str, Preset]] = [
    ("google.com", GOOGLE_WORKSPACE),
    ("googlemail.com", GOOGLE_WORKSPACE),
    ("protection.outlook.com", MICROSOFT_365),
    ("mx.microsoft", MICROSOFT_365),
    ("zoho.com", _host("Zoho Mail", "imappro.zoho.com", note=_ZOHO_NOTE)),
    ("zoho.eu", _host("Zoho Mail", "imappro.zoho.eu", note=_ZOHO_NOTE)),
    ("zoho.in", _host("Zoho Mail", "imappro.zoho.in", note=_ZOHO_NOTE)),
    ("zoho.com.au", _host("Zoho Mail", "imappro.zoho.com.au", note=_ZOHO_NOTE)),
    ("mail.icloud.com", ICLOUD),
    ("messagingengine.com", FASTMAIL),
    ("yahoodns.net", YAHOO),
    ("yandex.net", YANDEX),
    ("protonmail.ch", PROTON),
    ("privateemail.com", _host("Namecheap Private Email", "mail.privateemail.com")),
    ("titan.email", _host("Titan Mail", "imap.titan.email")),
    ("hostinger.com", _host("Hostinger Email", "imap.hostinger.com")),
    ("ionos.com", _host("IONOS", "imap.ionos.com")),
    ("ionos.de", _host("IONOS", "imap.ionos.de")),
    ("ionos.co.uk", _host("IONOS", "imap.ionos.co.uk")),
    ("secureserver.net", _host("GoDaddy Email", "imap.secureserver.net")),
    ("mail.ovh.net", _host("OVHcloud", "ssl0.ovh.net")),
    ("emailsrvr.com", _host("Rackspace Email", "secure.emailsrvr.com")),
    ("migadu.com", _host("Migadu", "imap.migadu.com")),
    ("mailbox.org", _host("mailbox.org", "imap.mailbox.org")),
    (
        "mx.cloudflare.net",
        Preset("Cloudflare Email Routing", None, "unsupported", note=FORWARDING_NOTE),
    ),
    ("improvmx.com", Preset("ImprovMX", None, "unsupported", note=FORWARDING_NOTE)),
    ("forwardemail.net", Preset("Forward Email", None, "unsupported", note=FORWARDING_NOTE)),
]


def preset_for_mx(mx_host: str) -> Preset | None:
    host = mx_host.lower().rstrip(".")
    for suffix, preset in MX_PRESETS:
        if host == suffix or host.endswith("." + suffix):
            return preset
    return None


def domain_of(email: str) -> str:
    return email.rsplit("@", 1)[-1].strip().lower().rstrip(".")


def preset_for(email: str) -> Preset | None:
    return PRESETS.get(domain_of(email))
