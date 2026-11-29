# IMAP inboxes (any other provider)

Besides Gmail and Outlook (OAuth), a workspace can read any inbox that serves **IMAP**: Yahoo, iCloud, Fastmail, Zoho, GMX, a company's own mail server, a cPanel host, and so on. The user signs in with the inbox's password, or an app password. Nothing needs registering: IMAP is on unless `IMAP_ENABLED=false`.

## Password or app password?

IMAP has no OAuth step, so Demux signs in like a desktop mail app does. The protocol doesn't care which kind of password it gets: an app password is just a password the provider generated for one app. Whether the *account* password works is the provider's choice:

| Provider | What IMAP accepts |
|---|---|
| Self-hosted servers, cPanel/Plesk hosting, most ISPs, GMX, WEB.DE, Zoho (without 2FA) | The account password (IMAP may need enabling in the settings) |
| Gmail, Yahoo, AOL, iCloud, Fastmail, Yandex, Mail.ru, Zoho (with 2FA) | An **app password** only |
| Outlook.com, Hotmail, Microsoft 365 | No passwords: use "Continue with Microsoft" |
| Proton Mail, Tuta | No IMAP that a server can reach |

## Finding the server

The form has two steps, like a mail app: the user types the address, Demux finds the server (`backend/app/mail/discovery.py`), then asks for whatever that inbox needs. Discovery follows Thunderbird's order and stops at the first answer:

1. **Known providers** by domain (`imap_presets.PRESETS`: gmail.com, yahoo.com, icloud.com, ...). No network.
2. **MX records** against known mail hosts (`imap_presets.MX_PRESETS`). This catches company domains: Google Workspace and Microsoft 365 get their provider's button (no password), Zoho, Namecheap, Titan, IONOS, GoDaddy, OVH and others get their fixed IMAP server, and forwarding services (Cloudflare Email Routing, ImprovMX, Forward Email) are flagged as having no mailbox.
3. **The provider's own config file**: `https://autoconfig.<domain>/mail/config-v1.1.xml`, then `https://<domain>/.well-known/autoconfig/mail/config-v1.1.xml`. The domain is user input, so the request goes only to a vetted public address (pinned, TLS checked against the name, no redirects, 200 KB cap). The address is never sent.
4. **Mozilla's ISPDB** (`autoconfig.thunderbird.net`), the database Thunderbird uses: for the domain, then for the MX host's own domain (small ISPs). Only the domain is sent, never the address.
5. **SRV records** (RFC 6186): `_imaps._tcp.<domain>` (TLS), then `_imap._tcp.<domain>` (STARTTLS).
6. **A probe**: `imap.<domain>`, `mail.<domain>` and the first MX hosts, checked for TLS with a valid certificate on 993. Otherwise `imap.<domain>` is offered as a guess, the server fields open, and the form says it couldn't find the server.

Steps 2 to 5 run in parallel, and each lookup gives up after 3 to 4 seconds. Config files with cleartext-only servers, non-IMAP ports, or DTD/entity declarations are ignored. The response's `source` says which step answered; the log has the same (never the address or the domain).

Gmail and Google Workspace show the Google button first, with "Use an app password instead" for accounts where an admin blocks third-party sign-in. Microsoft 365 shows only the Microsoft button, since it refuses passwords over IMAP. The user can always change the server, port, security and username.

## How it fits together

- **Connect:** `POST /api/v1/me/mailboxes/imap/settings` finds the server for an address (above). `POST /api/v1/me/mailboxes/imap` signs in (LOGIN, then EXAMINE INBOX) and saves the inbox only if that works, so a wrong password shows up at once in the form. With `workspace_id` it reconnects that workspace's inbox, which must be the same server and username. Both routes need access (402 otherwise), and each is limited to 10 tries per user per 15 minutes, so the form can't be used to guess passwords.
- **Storage:** `mail_connections` with `provider = imap` and `imap_host`, `imap_port`, `imap_security`, `imap_username`. The password is Fernet-encrypted in `refresh_token_enc` (`MailConnection.password_enc` is the same column). It never leaves the backend, and admin pages never show the server.
- **Network safety:** the server name is user input, so `connect` (`backend/app/mail/imap.py`) resolves it, refuses it if any address is private, loopback, link-local or otherwise non-public, and connects to the vetted address (no second DNS lookup). Only ports 993 (TLS) and 143 (STARTTLS) are accepted. Certificates are always verified, and STARTTLS is required on 143, so a password never travels in clear.
- **Reading:** `ImapMailbox` has the same interface as the Gmail and Outlook mailboxes. It is read-only by construction: EXAMINE, never SELECT; `BODY.PEEK`, so unread mail stays unread; no STORE, COPY or EXPUNGE. It searches the `\All` folder when there is one, otherwise every folder except junk, trash and drafts.
- **Threads:** IMAP has none, so messages are grouped by the first Message-ID in `References` (else `In-Reply-To`, else their own). The thread id encodes that root, and `get_thread` finds the thread with `HEADER` searches.
- **Search:** the agent still writes Gmail syntax. `backend/app/mail/imap_query.py` translates it to IMAP SEARCH, with Gmail's precedence (`OR` binds tighter than the implicit AND). Labels, `has:`, `filename:` and negated terms are dropped (that only broadens a search). Non-ASCII words are sent as UTF-8 literals.
- **Expiry:** when the server rejects the stored password (changed or revoked), the run fails with `reconnect_required` and the connection is marked `needs_reconnect`. The workspace banner and the profile row then ask for the password again.

## Local testing with Dovecot

Not in prod: `IMAP_ALLOW_PRIVATE_HOSTS=true` also allows private addresses and any port, and `IMAP_CA_FILE` adds a CA bundle to trust (a self-signed test certificate). With a local Dovecot listening on 10993 (TLS) / 10143 (STARTTLS) and a self-signed `localhost` certificate:

```env
IMAP_ALLOW_PRIVATE_HOSTS=true
IMAP_CA_FILE=/path/to/dovecot/cert.pem
```

Then connect `localhost`, port 10993, SSL/TLS, from the create page. The unit tests don't need a server: `backend/tests/imap_fake.py` stands in for imaplib and fails any command that could change mail.
