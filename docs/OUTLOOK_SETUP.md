# Outlook setup (Microsoft Entra app registration)

Demux reads Outlook mailboxes (outlook.com, hotmail.com, live.com, and Microsoft 365 work or school accounts) through **Microsoft Graph**, with an OAuth app you register once in **Microsoft Entra ID**. This guide gives you the three values Demux needs:

```env
MICROSOFT_CLIENT_ID=<Application (client) ID>
MICROSOFT_CLIENT_SECRET=<client secret Value>
MICROSOFT_TENANT=common
```

It takes about 10 minutes. Register the app with the Microsoft account that will own it (for example `usedemux@outlook.com`). Any Outlook user can then connect their own mailbox to their Demux account.

## How it fits together

- Inboxes belong to the account: a user connects Gmail, Outlook or both, one of each (`mail_connections` table). Every workspace reads **one** of them (`workspaces.mail_provider`); with both connected, the create page asks which.
- The backend owns the OAuth flow, the same way it does for Gmail. The browser goes to `/api/v1/auth/microsoft/login`, Microsoft sends it back to `/api/v1/auth/microsoft/callback`, and the tokens are stored encrypted with the user's key (AES-256-GCM, `docs/DATA_SECURITY.md`). The frontend never sees them.
- Scopes: `Mail.Read` (read mail, never send or change it), `User.Read` (the mailbox address), `offline_access` (a refresh token, so syncing keeps working), plus `openid email profile`.
- The agent keeps writing Gmail-style searches. `backend/app/mail/kql.py` translates them into Graph's KQL `$search`, and `backend/app/mail/outlook.py` reads the conversations.

## 1. Open the Microsoft Entra admin center

1. Go to <https://entra.microsoft.com> and sign in with the Microsoft account that will own the app (e.g. `usedemux@outlook.com`).
2. In the left menu open **Entra ID → App registrations** (in older layouts: **Identity → Applications → App registrations**).

> **A personal account (outlook.com, hotmail.com) usually has no Microsoft Entra tenant**, so the portals can't sign it in. You'll see one of these, in any browser:
> - `login_required: AADSTS50058: A silent sign-in request was sent but no user is signed in.`
> - `Selected user account does not exist in tenant 'Microsoft Services' and cannot access the application ... The account needs to be added as an external user in the tenant first.`
>
> Fix: give the account a tenant by creating the free Azure account at <https://azure.microsoft.com/free> (**Start free**) with the same Microsoft account. Microsoft asks for a phone number and a card to verify you. App registrations are part of Microsoft Entra ID Free, so they don't use the trial credit and nothing is billed unless you upgrade. Once sign-up finishes, open <https://portal.azure.com> (a fresh window helps), check the top right shows **Default Directory**, and search **App registrations** in the top bar. Then continue with step 2.
>
> Or register the app in a Microsoft 365 work tenant you already administer. The owner of the registration doesn't have to be the inbox you test with: only the "Supported account types" choice below matters, and `usedemux@outlook.com` can still connect its inbox.

## 2. Register the app

1. Click **New registration**.
2. **Name:** `Demux` (people see this name on Microsoft's consent screen).
3. **Supported account types:** choose **Accounts in any organizational directory (Any Microsoft Entra ID tenant - Multitenant) and personal Microsoft accounts (e.g. Skype, Xbox)**. Newer layouts call it **Any Entra ID Tenant + Personal Microsoft accounts**.
   This option is required: it lets outlook.com and hotmail.com users sign in. The other options reject personal accounts.
4. **Redirect URI:** platform **Web**, value:
   ```
   http://localhost:8000/api/v1/auth/microsoft/callback
   ```
   It must match `BACKEND_URL` + `/api/v1/auth/microsoft/callback` exactly (no trailing slash). Microsoft accepts `http://` only for `localhost`.
5. Click **Register**.
6. On the app's **Overview** page, copy **Application (client) ID** → `MICROSOFT_CLIENT_ID`.
   (Leave the *Directory (tenant) ID* alone. Demux uses the `common` endpoint so that every kind of Microsoft account works.)

## 3. Create a client secret

1. In the app, open **Certificates & secrets → Client secrets → New client secret**.
2. Description: `demux-dev`. Expires: the longest option (24 months), or shorter if you prefer.
3. Click **Add**, then **copy the `Value` column right away** → `MICROSOFT_CLIENT_SECRET`.
   The value is shown only once. Do not copy the *Secret ID*: that is a different string, and Microsoft rejects it with `AADSTS7000215`.
4. Put a reminder in your calendar before the expiry date. When the secret expires, Outlook syncs fail with a `mail_error` and the worker logs `microsoft rejected the client`. Users are **not** asked to reconnect: create a new secret, update `.env`, restart, and syncing resumes.

## 4. Add the API permissions

1. Open **API permissions → Add a permission → Microsoft Graph → Delegated permissions**.
2. Tick:
   - `Mail.Read` (under *Mail*)
   - `offline_access`, `openid`, `email`, `profile` (under *OpenId permissions*)
   - `User.Read` is usually already there; keep it.
3. Click **Add permissions**.

You don't need **Grant admin consent** for personal accounts: each user approves these permissions on Microsoft's screen the first time they connect. (A Microsoft 365 work tenant may require its admin to approve apps from unverified publishers; see *Before production*.)

## 5. Check Authentication

Open **Authentication** and confirm:
- Under **Web → Redirect URIs** there is `http://localhost:8000/api/v1/auth/microsoft/callback`.
- **Implicit grant and hybrid flows**: both boxes unticked (Demux uses the authorization code flow).
- **Supported account types** reads *multitenant and personal Microsoft accounts*. If you picked the wrong option at registration, change `signInAudience` to `AzureADandPersonalMicrosoftAccount` in **Manifest**.

## 6. Configure Demux

In the repo-root `.env`:

```env
MICROSOFT_CLIENT_ID=00000000-0000-0000-0000-000000000000
MICROSOFT_CLIENT_SECRET=your-secret-value
MICROSOFT_TENANT=common
```

Then apply the migration and restart the API and the worker so they read the new values:

```bash
make migrate
make restart        # Docker stack; natively, restart `make backend` and `make worker`
```

`GET /api/v1/me` now lists `"mail_providers": ["gmail", "outlook"]`, and the create page shows **Continue with Microsoft**. While the two values are empty, the button is hidden and `/auth/microsoft/login` answers 503 `mail_not_configured`.

## 7. Try it

1. Send a few test emails to the Outlook address, for example two or three "invoice" emails from your Gmail.
2. Open <http://localhost:3000>, sign in, and click **Create workspace**.
3. Click **Continue with Microsoft**, pick the Outlook account (`usedemux@outlook.com`), and accept *Read your mail* and *Maintain access to data you have given it access to*. Microsoft shows "unverified" until the publisher is verified; that's expected in development.
4. You're back on the create page with **Reading usedemux@outlook.com** under the prompt. Type a prompt ("Track my invoices") and click **Build**.
5. To add Gmail too, click **Connect Gmail** under the prompt (or **Profile → Inboxes → Connect**). With both connected, the create page shows a **Gmail / Outlook** picker under the prompt: pick one for each workspace. **Profile → Inboxes** lists both, the workspaces reading each, and lets you reconnect or disconnect one without touching the other.

With `DEV_FAKE_MAILBOX` set (dev only), workspaces that read a real inbox read that inbox. Only a workspace created while no inbox is connected reads the sample mailbox.

## Troubleshooting

| What you see | Cause and fix |
|---|---|
| Opening the portal: `AADSTS50058 ... no user is signed in`, then `Selected user account does not exist in tenant 'Microsoft Services'` | The Microsoft account has no Entra tenant (normal for outlook.com). Create the free Azure account with it, then use portal.azure.com (step 1). |
| `AADSTS50011: The redirect URI ... does not match` | The redirect URI in Entra must equal `BACKEND_URL` + `/api/v1/auth/microsoft/callback`, character for character. |
| `unauthorized_client: The client does not exist or is not enabled for consumers` | Supported account types doesn't include personal accounts. Fix it in **Authentication**, or set `signInAudience` to `AzureADandPersonalMicrosoftAccount` in **Manifest**. |
| `AADSTS700016: Application ... was not found` | `MICROSOFT_CLIENT_ID` is wrong (or the app was deleted). |
| `AADSTS7000215: Invalid client secret` | You copied the *Secret ID* instead of the *Value*, or the secret expired. Create a new one. |
| Back on Demux with "Demux needs permission to read your Outlook mail" | `Mail.Read` was not granted. Check step 4 and connect again. |
| "Your workspaces read … Sign in with that account to reconnect it." | Reconnect must use the same Microsoft account your workspaces already read. To read another Outlook, disconnect it in **Profile → Inboxes** first, then connect the other account (the workspaces reading Outlook then read it). |
| Workspace shows **Outlook needs reconnecting** | Microsoft rejected the refresh token: the user revoked access at account.live.com/consent/Manage, changed their password, or didn't use Demux for 90 days. Click **Reconnect Outlook**. |

## Before production

1. In **Authentication → Web**, add the production redirect URI, `https://<your API host>/api/v1/auth/microsoft/callback`, and set `BACKEND_URL` to that host. You can keep one app for both environments or register a second one for production.
2. Use a production-only client secret, stored like your other secrets, with an expiry reminder.
3. **Publisher verification** (Branding & properties → Publisher domain, then verify with a Microsoft AI Cloud Partner Program ID). Until the publisher is verified, Microsoft labels the app "unverified", and many work or school tenants block users from consenting to it.
4. Fill in **Branding & properties** (logo, home page, terms and privacy URLs: `https://www.usedemux.com/privacy`).
