"use client";

/**
 * Connecting the inbox a workspace reads, from the browser. Gmail and Outlook go through
 * OAuth, owned by the backend: the page sends the user to `connectMailUrl(...)` (a
 * full-page navigation), the provider sends them back to that page with
 * `?mail=connected&provider=…` or `?error=<code>&provider=…`, which `useMailReturn()`
 * reads once and clears.
 *
 * - For the next workspace (the create page): `connectMailUrl(provider, { next: "new" })`.
 * - To reconnect a workspace's inbox: `{ next: "workspace" | "profile", workspace: id }`.
 *   It must be the account the workspace already reads (`wrong_account` otherwise).
 *
 * Any other provider is IMAP: a form on the page (`components/mail/ImapForm.tsx`) posts
 * the address, password and server to `api.connectImap`, which signs in before saving.
 * There is no redirect; reconnecting asks for the password again.
 */
import { startTransition, useEffect, useState } from "react";
import { API_URL, type Mailbox, type MailProvider } from "./api";

export const PROVIDERS: Record<
  MailProvider,
  { label: string; company: string; path: string }
> = {
  gmail: { label: "Gmail", company: "Google", path: "google" },
  outlook: { label: "Outlook", company: "Microsoft", path: "microsoft" },
  imap: { label: "IMAP", company: "another provider", path: "" },
};

/** Gmail and Outlook connect through their provider's page; IMAP through a form. */
export function isOAuth(provider: MailProvider): boolean {
  return provider !== "imap";
}

/** How the UI names an inbox's provider: an IMAP inbox goes by its address. */
export function mailboxLabel(m: Mailbox): string {
  return m.provider === "imap" ? m.email : PROVIDERS[m.provider].label;
}

/** Pages the provider can return to (the backend keeps the same fixed list). */
export type MailReturnPage = "new" | "profile" | "workspace";

export function connectMailUrl(
  provider: MailProvider,
  opts: { next: MailReturnPage; workspace?: string },
): string {
  const params = new URLSearchParams({ next: opts.next });
  if (opts.workspace) params.set("workspace", opts.workspace);
  return `${API_URL}/api/v1/auth/${PROVIDERS[provider].path}/login?${params}`;
}

/** Reconnect a workspace's own inbox (same provider; the account is checked on return). */
export function reconnectUrl(mailbox: Mailbox, next: MailReturnPage): string {
  return connectMailUrl(mailbox.provider, {
    next,
    workspace: mailbox.workspace_id ?? undefined,
  });
}

function errorMessage(code: string, provider: MailProvider | null): string {
  const p = provider ? PROVIDERS[provider] : null;
  const label = p?.label ?? "Your inbox";
  const company = p?.company ?? "The provider";
  switch (code) {
    case "denied":
      return `${label} wasn't connected: the ${company} screen was closed or cancelled.`;
    case "bad_state":
      return "That link expired. Try again.";
    case "failed":
      return `${company} didn't let us connect. Try again.`;
    case "scope_missing":
      return provider === "outlook"
        ? "Demux needs permission to read your Outlook mail. Accept it on Microsoft's screen and try again."
        : "Demux needs read access to Gmail. Tick the Gmail box on Google's screen and try again.";
    case "wrong_account":
      return "This workspace reads another account. Sign in with that account to reconnect it.";
    case "no_offline_access":
      return `${company} didn't let Demux stay connected. Try again.`;
    case "not_found":
      return "That workspace no longer exists.";
    default:
      return `${label} wasn't connected. Try again.`;
  }
}

export type MailReturn = {
  connected: boolean;
  provider: MailProvider | null;
  code: string | null; // the error code, e.g. "wrong_account"
  error: string | null; // the message to show
};

export function useMailReturn(): MailReturn {
  const [result, setResult] = useState<MailReturn>({
    connected: false,
    provider: null,
    code: null,
    error: null,
  });

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const code = params.get("error");
    const connected = params.get("mail") === "connected";
    const raw = params.get("provider");
    const provider: MailProvider | null =
      raw === "gmail" || raw === "outlook" ? raw : null;
    if (code || connected)
      startTransition(() =>
        setResult({
          connected,
          provider,
          code,
          error: code ? errorMessage(code, provider) : null,
        }),
      );
    if (window.location.search)
      window.history.replaceState(null, "", window.location.pathname);
  }, []);

  return result;
}

/** The inbox waiting for the user's next workspace, if any. */
export function nextMailbox(mailboxes: Mailbox[]): Mailbox | null {
  return mailboxes.find((m) => m.workspace_id === null) ?? null;
}

export function readable(m: Mailbox): boolean {
  return m.connected && !m.needs_reconnect;
}
