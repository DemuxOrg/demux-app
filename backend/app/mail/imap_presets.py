"""IMAP settings of well-known providers, by email domain (the connect form's defaults).

Signing in to IMAP takes a password, but many large providers refuse the account
password over IMAP: they want an *app password* (a separate password generated in the
account's security settings), or OAuth only. The preset says which, so the form asks
for the right thing before the first attempt fails:

- `password`: the account password works (IMAP may need enabling in the settings).
- `app_password`: generate an app password (two-step verification is usually needed).
- `oauth`: password sign-in is off for IMAP: use the provider's own button instead.
- `unsupported`: no IMAP from a server (Proton only offers it through its Bridge app
  on the user's computer; Tuta has none).

Unknown domains get `imap.<domain>` on port 993 as a guess; the user can change it.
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
    note="Microsoft no longer accepts passwords over IMAP. Connect it with Microsoft.",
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


def domain_of(email: str) -> str:
    return email.rsplit("@", 1)[-1].strip().lower().rstrip(".")


def preset_for(email: str) -> Preset | None:
    return PRESETS.get(domain_of(email))


def guess(email: str) -> Preset:
    """The preset for this address, else `imap.<domain>` on 993 (the most common)."""
    preset = preset_for(email)
    if preset is not None:
        return preset
    return Preset(domain_of(email), f"imap.{domain_of(email)}", "password")
