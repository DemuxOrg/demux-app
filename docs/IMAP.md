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

The form knows the common providers (`backend/app/mail/imap_presets.py`). For those it asks for an app password, links to where to make one, or points to the Google/Microsoft button. For other domains it suggests `imap.<domain>`, or `mail.<domain>` if only that one answers TLS on port 993. The user can change the server, port, security and username.

## How it fits together

- **Connect:** `POST /api/v1/me/mailboxes/imap/settings` suggests the server for an address. `POST /api/v1/me/mailboxes/imap` signs in (LOGIN, then EXAMINE INBOX) and saves the inbox only if that works, so a wrong password shows up at once in the form. With `workspace_id` it reconnects that workspace's inbox, which must be the same server and username. Both routes need access (402 otherwise), and each is limited to 10 tries per user per 15 minutes, so the form can't be used to guess passwords.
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
