"use client";

/**
 * Connecting the user's inboxes, Gmail and/or Outlook (one of each, on the account), from
 * the browser. Each workspace reads one of them. The backend owns both OAuth flows: the
 * page sends the user to `connectMailUrl(...)` (a full-page navigation), the provider
 * sends them back to that page with `?mail=connected&provider=…` or
 * `?error=<code>&provider=…`, which `useMailReturn()` reads once and clears.
 *
 * - Connect or reconnect: `connectMailUrl(provider, { next: "new" | "profile" })`, or
 *   `{ next: "workspace", workspace: id }` to come back to a workspace.
 * - Reconnecting an inbox a workspace reads must be the same account (`wrong_account`
 *   otherwise); to switch account, the user disconnects it first.
 */
import { startTransition, useEffect, useState } from "react";
import { API_URL, type Mailbox, type MailProvider } from "./api";

export const PROVIDERS: Record<
  MailProvider,
  { label: string; company: string; path: string }
> = {
  gmail: { label: "Gmail", company: "Google", path: "google" },
  outlook: { label: "Outlook", company: "Microsoft", path: "microsoft" },
};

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
      return `Your workspaces read another ${label} account. Sign in with that account to reconnect it, or disconnect it from your profile first.`;
    case "no_offline_access":
      return `${company} didn't let Demux stay connected. Try again.`;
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

/** The user's connected inbox for `provider`, if any. */
export function mailboxFor(
  mailboxes: Mailbox[],
  provider: MailProvider | null | undefined,
): Mailbox | null {
  return mailboxes.find((m) => m.provider === provider) ?? null;
}

export function readable(m: Mailbox): boolean {
  return !m.needs_reconnect;
}
