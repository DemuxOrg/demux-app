# Data security: what Demux stores, how, and who can read it

This is the reference for any question about user data: from a customer, from Google's
security assessment (CASA) or from a security questionnaire. Code: `backend/app/core/crypto.py`
(encryption), `backend/app/models/` (tables), migration `20261205_5c1e9a7d2b40`.

## 1. The short version

- **We never store emails.** The worker reads emails from Gmail or Outlook while a run
  is going, the agent extracts what the workspace needs (an invoice's amount and due
  date, say), and the email itself is dropped. Only the provider's message ids are kept,
  to know what was already read and to link "Open email" back to the inbox.
- **Everything private is encrypted at rest** with AES-256-GCM: every workspace's
  content with **that workspace's own key**, every inbox connection (address and OAuth
  tokens) with **a key unique to its user**. The database, its dumps and its backups
  hold only ciphertext for these.
- **Login secrets are hashed:** passwords (scrypt) and login codes. Session tokens are
  stored as-is: like any session store, a live token read from the database could call
  the API until it expires or the user signs out. (From 2026-12-05 to 12-08 the API also
  required the cookie's signature; that signed every production user out when the
  frontend and API held different `BETTER_AUTH_SECRET`s, so the token decides again and a
  mismatch is only logged.)
- **The keys are not in the database.** One master key (`DATA_ENCRYPTION_KEY`) lives in
  the environment / secret manager of the API and the worker; every per-workspace and
  per-user key is derived from it when needed and never stored.
- **The service itself can decrypt**, because it has to: the worker syncs inboxes while
  users are offline and the agent works on the data. So we can say "a stolen database
  or backup reveals nothing", but **not** "we can't read your data" (see §6).

## 2. Architecture: where data lives and moves

```
 Browser ──HTTPS──► Frontend (Next.js, better-auth: login only)
    │                    │ reads/writes users, auth_* tables
    │                    ▼
    └──HTTPS──► API (FastAPI) ◄──────────────► PostgreSQL
                    ▲                          (ciphertext for all user content)
                    │ same DATA_ENCRYPTION_KEY
                 Worker ──OAuth tokens──► Gmail API / Microsoft Graph (reads emails)
                    │
                    └──email text──► LLM provider (level 2, outside this document)
```

| Place | What is there | Protected how |
|---|---|---|
| PostgreSQL tables | Accounts, workspaces, records, history, inbox connections | User content encrypted (AES-256-GCM, per-owner keys); login secrets hashed |
| Postgres backups | Same as the tables | Same ciphertext. Backups from **before** the migration still hold plaintext: delete them (§8) |
| API / worker memory | Decrypted values while a request or run uses them; email text during a run | Never written to disk or logs |
| Logs | Ids, counts, statuses, durations | Rule: never email content, prompts or extracted data (CLAUDE.md) |
| LLM provider | Email text the agent reads, the prompt, the records | Level 2: their terms and retention |
| The user's browser | Their own workspace, decrypted by the API for them | HTTPS, httpOnly session cookie |
| Dev transcripts (`backend/.runs/`) | Full agent conversations, emails included | Dev only: needs `AGENT_DEBUG_TRANSCRIPTS=true` **and** `ENV=dev`; impossible in production |

## 3. Every table, column by column

🔒 = encrypted (stored as `bytea` ciphertext in a `<name>_enc` column). # = hashed.
Everything else is stored as is.

### Accounts and login (written by better-auth in the frontend)

| Table | Columns | Notes |
|---|---|---|
| `users` | id, email, name, first_name, last_name, email_verified, image, is_admin, created/updated | The login identity. Clear, because better-auth looks people up by email. |
| `auth_accounts` | user_id, provider_id ("credential"), **password #** | scrypt hash: can't be reversed. The token columns stay empty (no social login). |
| `auth_sessions` | user_id, token, expires_at, ip_address, user_agent | One row per signed-in browser. The frontend requires the cookie's HMAC signature (`BETTER_AUTH_SECRET`); the API looks the token up and only logs a signature mismatch (§1). |
| `auth_verifications` | identifier (email + purpose), **value #**, expires_at | The 6-digit login codes, hashed (`storeOTP: "hashed"`), valid 10 minutes. |

### Access and billing

| Table | Columns | Notes |
|---|---|---|
| `billing_customers` | stripe_customer_id, email, subscription id/status, trial end | Mirrored from Stripe. **No card or payment details**: Stripe keeps those. |
| `access_grants` | email, note (typed by an admin), expires/revoked | Free access given from /admin. |

### Inbox connections

| Table | Columns | Notes |
|---|---|---|
| `mail_connections` | user_id, provider (gmail/outlook), **email 🔒**, account_id, **access_token 🔒**, **refresh_token 🔒**, token_expires_at, needs_reconnect | Encrypted with the **user's** key. `account_id` is the provider's opaque account number (Google `sub`, Microsoft id): it opens nothing by itself. The tokens are what can read the inbox: they never leave the backend. |

### Workspaces and what the agent produces

| Table | Columns | Notes |
|---|---|---|
| `workspaces` | id, user_id, short_id, **name 🔒**, **prompt 🔒**, **config 🔒** (the agent's mail search queries), **guide 🔒** (the agent's notes), **app_html 🔒** (the generated app), **data 🔒** (the records), **last_error 🔒**, record_count, status, palette, mail_provider, versions, dates | Encrypted with the **workspace's** key. `record_count` is a plain number kept for /admin. |
| `runs` | workspace_id, kind (build/sync/edit), status, **input 🔒** (edit messages, setup questions and answers, look), **events 🔒** (progress labels), **summary 🔒**, **error 🔒**, no_new_emails, tokens, cost, dates | One row per agent job. |
| `changes` | workspace_id, run_id, **record_type 🔒**, **record_id 🔒**, op (create/update/delete), **before 🔒**, **after 🔒**, source_message_ids, created_at | The history of every record change. |
| `snapshots` | workspace_id, run_id, **data 🔒**, **guide 🔒**, **app_html 🔒**, **config 🔒**, created_at | The last 10 states of a workspace, for Undo. |
| `processed_messages` | workspace_id, message_id, thread_id, run_id, created_at | Provider ids only (e.g. `18c3f2a9…`): they reveal nothing without the inbox's tokens. |
| `workspace_creations` | user_id, workspace_id, created_at | Counts the monthly allowance; survives deletion. |
| `workspace_allowance_grants` | user_id, month, extra, granted_by | Extra workspaces given by support. |

### Usage and staff

| Table | Columns | Notes |
|---|---|---|
| `llm_calls` | run/workspace/user ids, phase, model, provider, token counts, prices, cost, latency, status | No content. |
| `mailbox_daily_stats` | user_id, date, messages_received | A count from message ids; no email is fetched. |
| `admin_audit` | admin id/email, method, route, target ids, date | One row per admin request. |
| `demo_seeds`, `eval_runs` | admin prompts, counts, scores | Synthetic data only (the demo inbox, the eval fixtures), never a user's inbox. |

## 4. What we do **not** store

- Emails: no bodies, subjects, senders, recipients or attachments, and no copy of the
  inbox. Only what the agent puts in a record, and that is encrypted.
- Passwords in clear (scrypt hash only) and login codes in clear (hash only).
- Google or Microsoft passwords: we never see them (OAuth).
- Card or bank details: Stripe holds them; we keep the subscription status.
- Anything in logs beyond ids, counts and statuses.

## 5. How the encryption works

**Algorithm.** AES-256-GCM (authenticated encryption: any change to a stored value is
detected and refused), with a fresh random 96-bit nonce for every write, so the same
value stored twice looks different each time.

**Keys.**

```
DATA_ENCRYPTION_KEY  (32 random bytes, secret manager: never in the database)
   │  HKDF-SHA-256, info = "demux/v1/workspace/<workspace id>"
   ├─► workspace key  ──► that workspace's name, prompt, records, app, runs, history, snapshots
   │  HKDF-SHA-256, info = "demux/v1/user/<user id>"
   └─► user key       ──► that user's inbox address and OAuth tokens
```

Derived keys are computed in memory when needed and never stored, so there is no key
table to steal. Each value is also bound to its place: the associated data is
`<table>.<column>/<owner id>`, so a value copied into another workspace, column or user
fails to decrypt instead of being shown in the wrong place.

**Stored format** (`bytea`):
`0x01 (version) | key id (4 bytes) | nonce (12) | ciphertext | GCM tag (16)`. Inside the
ciphertext, one flag byte says whether the JSON/text was compressed (zlib, for values over
1 KB) before encryption. The key id names which master key encrypted it, which makes
rotation possible (§8).

**In the code.** Models expose plaintext attributes (`workspace.data`, `run.input`,
`conn.refresh_token`) through `sealed` descriptors; the mapped columns are the
`*_enc` ones. Raw SQL can't touch the plaintext: `update()`/`insert()` must call
`FIELD.seal(value, owner_id)`, and using an encrypted attribute in a query
(`Workspace.prompt == "x"`) raises an error instead of silently matching nothing.

**Post-quantum.** Everything stored uses symmetric cryptography only (AES-256,
HKDF-SHA-256, HMAC-SHA-256). The quantum attack on these (Grover) at best halves the key
strength, leaving 128 bits, which is out of reach. Shor's algorithm, which breaks RSA and
elliptic curves, has nothing to attack here: no public-key cryptography protects stored
data. For data in transit, enable hybrid post-quantum TLS (X25519MLKEM768) at the HTTPS
edge; modern browsers and Google's and Microsoft's APIs already support it.

**Cost.** For the largest workspace allowed (500 records, ~93 KB of JSON): decrypting
takes ~1.3 ms (each page load), encrypting ~4.3 ms (done by the worker, next to LLM calls
that take seconds). Compression makes it ~19 KB on disk, smaller than before. The 3-second
pulse reads no encrypted column.

## 6. Who can read what

| Who / what | Can they read users' data? |
|---|---|
| Someone with a database dump, a backup or the disk | **No.** They see the clear columns of §3: who has an account, names, dates, counts, costs, statuses. |
| SQL injection or a leaked read-only DB login | **No**, same as above, except that a live session token could call the API as that user until it expires (§1); login codes are hashed. |
| Someone with database console access (pgAdmin, the Scaleway console) | **No**, same as above. |
| Someone with only `DATA_ENCRYPTION_KEY` | **No**: they also need the database. |
| Someone with the database **and** `DATA_ENCRYPTION_KEY` (full production access) | **Yes.** Keep the key in the secret manager, give production access to as few people as possible, and never put the key next to a backup. |
| Demux staff in `/admin` | They see what users **typed**: workspace names, prompts and edit-chat messages, plus counts, costs and statuses. Never records, emails, guides, apps or run summaries (enforced by `backend/tests/test_admin.py`). |
| Someone who can deploy code | Yes: the running service decrypts in order to work. This is what "Stage 2" (confidential computing) would address; it was judged not needed for the MVP. |
| A future quantum computer | **No** for stored data (§5). |

## 7. What we can and can't say to customers

**Can say (true):**
- "We never store your emails. We keep only the details your workspace tracks, and
  those are encrypted."
- "Each workspace is encrypted with its own key (AES-256-GCM); your inbox connection
  with a key unique to you. A leaked database or backup reveals none of your data."
- "Your mailbox access tokens are encrypted and never leave our servers."
- "Our team doesn't browse your data. For support, staff can see the text of your
  requests (workspace prompts and chat messages), never your records or emails."
- "Our stored-data encryption uses AES-256 and SHA-256, which are considered secure
  against quantum computers."
- "Delete a workspace or your account and its data is deleted. Backups expire after
  [your backup retention]."

**Must not say (false today):**
- "We can't read your data", "zero-knowledge", "end-to-end encrypted": the service
  decrypts in order to work.
- "Even if our servers were hacked, your data is safe": not if the attacker gets the key
  as well as the database.
- "Deleting your account erases it from backups instantly": backups keep it until they expire.

## 8. Operations

### First deploy of this change (Scaleway)

Production deploys on every push to `main` (`.github/workflows/deploy.yml`): the
**worker** container starts first and runs the migrations (`scripts/start_worker.sh`),
then the API and the frontend. Container secrets stay on Scaleway between deploys, so
this is a **one-time** setup, done **before** the push:

| Container | Add | Why |
|---|---|---|
| worker | `DATA_ENCRYPTION_KEY` | Runs the migration (encrypts existing data), then reads and writes encrypted data |
| worker | `TOKEN_ENCRYPTION_KEY` (already there: keep it) | The migration decrypts the old Fernet tokens with it, once |
| API | `DATA_ENCRYPTION_KEY` (same value as the worker) | Reads and writes encrypted data |
| API | `BETTER_AUTH_SECRET` (optional, same value as the frontend) | Logs a session cookie signature mismatch |
| frontend | nothing new | Hashed login codes are a code change |

1. Generate the key once:
   `python3 -c "import os,base64;print(base64.b64encode(os.urandom(32)).decode())"`.
   Save it in the team's password manager (two people should be able to reach it).
   **Losing it loses all user data.**
2. Add the secrets above in the Scaleway console (Containers → each container →
   Settings → Secrets). Use Secrets, not plain environment variables.
3. Take a database backup just before pushing (it holds plaintext: keep it only until
   the migration is confirmed, then delete it). Push at a quiet time, with no build
   running: between the worker's migration and the new API being ready (about a minute),
   the old API can fail workspace requests.
4. If a secret is missing, nothing is half-done: without `DATA_ENCRYPTION_KEY` or
   `TOKEN_ENCRYPTION_KEY` the worker's migration stops and changes nothing, so the deploy
   fails before the API is touched. Without `DATA_ENCRYPTION_KEY` the new API refuses
   to start (after the migration ran): add the secret and redeploy.
5. Remove the old plaintext row versions from the table files:
   `VACUUM FULL workspaces, runs, changes, snapshots, mail_connections;`
6. Delete the backups taken before the migration (they hold plaintext) or note when they
   expire, and check that the database volume and its backups are encrypted at the
   storage level too (Scaleway setting).
7. Remove `TOKEN_ENCRYPTION_KEY` from the worker (and the API, if it has it).

To check that the API and the frontend hold the same `BETTER_AUTH_SECRET`, compare
the fingerprint each logs at startup (`BETTER_AUTH_SECRET fingerprint …` in the API's
logs, `[auth] BETTER_AUTH_SECRET fingerprint …` in the frontend's). If they differ, sign-in
still works; the API logs `session cookie signature does not match BETTER_AUTH_SECRET`.

After that, deploys need nothing new. Never change `DATA_ENCRYPTION_KEY` on a deploy:
a different value can't read the existing data (to replace it, follow the rotation below).

### Rotating the key (suspected leak, staff change, yearly)

1. Move the current key to `DATA_ENCRYPTION_OLD_KEYS`, set a new `DATA_ENCRYPTION_KEY`
   (API and worker), restart. New writes use the new key; old values still read.
2. `make reencrypt` (`python -m app.core.reencrypt` in the backend container) rewrites
   every value still under the old key. It is safe while the app runs and safe to repeat.
3. Remove the old key from `DATA_ENCRYPTION_OLD_KEYS`, restart.

Rotation protects future copies of the database. A dump already taken together with the
old key stays readable: rotation can't undo a past leak.

### Local development

`make setup` / `make up` add `DATA_ENCRYPTION_KEY` to `.env`; the next start migrates the
dev database. Never change that key on a database that has data (it becomes unreadable;
`make reset` starts over). Native dev (`make backend` + `make frontend`): the frontend's
`BETTER_AUTH_SECRET` (in `frontend/.env.local`) should equal the one in `.env`, or the API
logs a signature mismatch on every request.

## 9. Rules for developers

- A new column that holds what a user typed, what came from an email, or what the agent
  produced is encrypted: a `<name>_enc` `LargeBinary` column, a `SealedField` with a new
  label, and a `sealed(...)` attribute; plus the migration. Labels never change once data
  exists (they are part of each value's associated data).
- `update()`, `insert()` and `text()` statements seal values themselves
  (`WORKSPACE_DATA.seal(data, workspace_id)`); JSON two writers share (a run's input or
  events) is changed under a row lock (`runs.update_input`), not with SQL `||`.
- Filter on clear columns (ids, statuses, dates, flags like `no_new_emails`), never on
  encrypted ones; add a clear derived column when SQL needs one (like `record_count`),
  only if it reveals nothing about the content.
- `backend/tests/test_crypto.py::test_database_holds_no_plaintext` reads every column of
  the user-data tables raw; add a new table to it.
