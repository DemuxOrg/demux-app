"use client";

/**
 * Signing in to an inbox over IMAP: any provider other than Google and Microsoft
 * (theme.md §8, 1b). The backend signs in before it saves anything, so a wrong password
 * or server is reported here, never discovered later by a failed build.
 *
 * - `ImapForm` (the create page): email and password; once the email is entered the
 *   backend suggests the server (a preset, or `imap.`/`mail.<domain>` if it answers) and
 *   says what the provider wants: an app password (a note with the link to make one),
 *   its own button (Gmail, Outlook), or nothing Demux can use (Proton, Tuta). "Change"
 *   shows the server, port, security and username.
 * - `ImapReconnect` (profile row, workspace banner): the password only; the server and
 *   username stay the ones the workspace already reads.
 */
import { ArrowUpRight } from "lucide-react";
import { type FormEvent, useId, useRef, useState } from "react";
import { Button } from "@/components/ui/Button";
import { Field } from "@/components/ui/Field";
import { Spinner } from "@/components/ui/Spinner";
import {
  api,
  ApiError,
  handleAuthError,
  type ImapSettings,
  type Mailbox,
  type MailProvider,
  type Me,
} from "@/lib/api";
import { ProviderButton } from "./ProviderButton";

type Security = "ssl" | "starttls";
const PORTS: Record<Security, number> = { ssl: 993, starttls: 143 };
const SECURITY_LABEL: Record<Security, string> = {
  ssl: "SSL/TLS",
  starttls: "STARTTLS",
};
const ADDRESS = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;

function failure(e: unknown): string {
  if (e instanceof ApiError) {
    // Pydantic's field errors ("body.port: …") are not for people.
    if (e.code === "validation_error" && e.message.startsWith("body."))
      return "Check the email address and the server settings.";
    return e.message;
  }
  return "Couldn't reach Demux. Try again.";
}

export function ImapForm({
  providers,
  onConnected,
  onBack,
}: {
  providers: MailProvider[]; // the provider buttons this server offers
  onConnected: (me: Me) => void;
  onBack: () => void;
}) {
  const id = useId();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [settings, setSettings] = useState<ImapSettings | null>(null);
  const [host, setHost] = useState("");
  const [port, setPort] = useState(993);
  const [security, setSecurity] = useState<Security>("ssl");
  const [username, setUsername] = useState("");
  const [editing, setEditing] = useState(false); // the server fields are shown
  const [looking, setLooking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const looked = useRef(""); // the address the settings are for

  async function lookup(address: string): Promise<string | null> {
    const value = address.trim();
    if (!ADDRESS.test(value)) return null;
    if (looked.current === value) return host || null;
    looked.current = value;
    setLooking(true);
    try {
      const found = await api.imapSettings(value);
      setSettings(found);
      if (found.server) {
        setHost(found.server.host);
        setPort(found.server.port);
        setSecurity(found.server.security);
      }
      if (!found.verified) setEditing(true); // a guess: let them check it
      return found.server?.host ?? null;
    } catch (e) {
      if (handleAuthError(e)) return null;
      setSettings(null);
      const guess = `imap.${value.split("@")[1].toLowerCase()}`;
      setHost((h) => h || guess);
      setEditing(true);
      return host || guess;
    } finally {
      setLooking(false);
    }
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    if (!ADDRESS.test(email.trim())) {
      setError("Enter the inbox's email address.");
      return;
    }
    const server = host || (await lookup(email));
    if (!server) {
      setEditing(true);
      setError("Enter your mail server, like imap.example.com.");
      return;
    }
    setBusy(true);
    try {
      const me = await api.connectImap({
        email: email.trim(),
        password,
        host: server,
        port,
        security,
        username: username.trim(),
      });
      onConnected(me);
    } catch (err) {
      if (!handleAuthError(err)) setError(failure(err));
    } finally {
      setBusy(false);
    }
  }

  function chooseSecurity(next: Security) {
    if (port === PORTS[security]) setPort(PORTS[next]);
    setSecurity(next);
  }

  const login = settings?.login ?? "password";
  const unsupported = login === "unsupported";
  const oauth =
    settings?.oauth && providers.includes(settings.oauth)
      ? settings.oauth
      : null;

  return (
    <form onSubmit={submit} className="flex flex-col gap-4" noValidate>
      {error && (
        <p
          role="alert"
          className="rounded-sm bg-danger-bg px-4 py-3 text-sm text-danger"
        >
          {error}
        </p>
      )}
      <Field
        id={`${id}-email`}
        label="Email"
        type="email"
        autoComplete="off"
        spellCheck={false}
        value={email}
        onChange={(e) => {
          setEmail(e.target.value);
          setError(null);
        }}
        onBlur={() => void lookup(email)}
        placeholder="you@example.com"
        required
      />
      {settings?.note && (
        <div
          className={`flex flex-col gap-3 rounded-sm px-4 py-3 text-sm ${
            unsupported
              ? "bg-surface-2 text-ink-2"
              : "bg-violet-soft text-violet-ink"
          }`}
        >
          <p>
            {settings.note}
            {settings.help_url && login === "app_password" && (
              <>
                {" "}
                <a
                  href={settings.help_url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex items-center gap-0.5 font-medium underline underline-offset-2"
                >
                  Create an app password
                  <ArrowUpRight size={14} aria-hidden />
                </a>
              </>
            )}
          </p>
          {oauth && <ProviderButton provider={oauth} />}
        </div>
      )}
      <Field
        id={`${id}-password`}
        label={login === "app_password" ? "App password" : "Password"}
        type="password"
        autoComplete="off"
        value={password}
        onChange={(e) => setPassword(e.target.value)}
        disabled={unsupported}
        required
      />
      {!editing ? (
        (looking || host) && (
          <p className="flex min-h-6 items-center gap-2 text-[13px] text-ink-3">
            {looking ? (
              <>
                <Spinner size={14} /> Finding your mail server…
              </>
            ) : (
              <>
                <span className="truncate">
                  Server: {host} · {port} · {SECURITY_LABEL[security]}
                </span>
                <button
                  type="button"
                  onClick={() => setEditing(true)}
                  className="shrink-0 rounded font-medium text-ink hover:underline"
                >
                  Change
                </button>
              </>
            )}
          </p>
        )
      ) : (
        <fieldset className="flex flex-col gap-4">
          <legend className="sr-only">Server settings</legend>
          <div className="flex gap-3">
            <div className="min-w-0 flex-1">
              <Field
                id={`${id}-host`}
                label="Server"
                autoComplete="off"
                spellCheck={false}
                value={host}
                onChange={(e) => setHost(e.target.value)}
                placeholder="imap.example.com"
              />
            </div>
            <div className="w-24">
              <Field
                id={`${id}-port`}
                label="Port"
                inputMode="numeric"
                value={String(port)}
                onChange={(e) =>
                  setPort(Number(e.target.value.replace(/\D/g, "")) || 0)
                }
              />
            </div>
          </div>
          <div className="flex flex-col gap-1.5">
            <span
              id={`${id}-security`}
              className="text-[13px] font-medium text-ink-2"
            >
              Security
            </span>
            <div
              role="radiogroup"
              aria-labelledby={`${id}-security`}
              className="flex gap-1 rounded-full bg-[rgba(12,26,46,.06)] p-1"
            >
              {(["ssl", "starttls"] as const).map((s) => (
                <button
                  key={s}
                  type="button"
                  role="radio"
                  aria-checked={security === s}
                  onClick={() => chooseSecurity(s)}
                  className={`h-10 flex-1 rounded-full text-[14px] font-medium transition-colors duration-150 ease-dmx focus-visible:ring-[3px] focus-visible:ring-violet/25 ${
                    security === s
                      ? "bg-surface text-ink shadow-pill"
                      : "text-ink-2 hover:text-ink"
                  }`}
                >
                  {SECURITY_LABEL[s]}
                </button>
              ))}
            </div>
          </div>
          <Field
            id={`${id}-username`}
            label="Username"
            autoComplete="off"
            spellCheck={false}
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            placeholder={email.trim() || "you@example.com"}
            hint="Only if it isn't your email."
          />
        </fieldset>
      )}
      <Button
        type="submit"
        loading={busy}
        disabled={unsupported || !password}
        className="mt-1 w-full justify-center"
      >
        Connect
      </Button>
      <div className="flex justify-center">
        <Button type="button" variant="quiet" onClick={onBack} disabled={busy}>
          Back
        </Button>
      </div>
    </form>
  );
}

/** A new password for an IMAP inbox a workspace already reads (same server). */
export function ImapReconnect({
  mailbox,
  onDone,
  onCancel,
  inBanner = false,
}: {
  mailbox: Mailbox;
  onDone: (me: Me) => void;
  onCancel?: () => void;
  inBanner?: boolean; // the workspace banner: compact, label visually hidden
}) {
  const id = useId();
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const server = mailbox.imap;

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!server || !password) return;
    setBusy(true);
    setError(null);
    try {
      onDone(
        await api.connectImap({
          email: mailbox.email,
          password,
          host: server.host,
          port: server.port,
          security: server.security,
          username: server.username,
          workspace_id: mailbox.workspace_id,
        }),
      );
    } catch (err) {
      if (!handleAuthError(err)) setError(failure(err));
    } finally {
      setBusy(false);
    }
  }

  const label = `Password for ${mailbox.email}`;
  return (
    <form
      onSubmit={submit}
      className={`flex w-full flex-col gap-2 ${inBanner ? "" : "pt-1"}`}
    >
      <div className="flex flex-wrap items-end gap-3">
        {inBanner ? (
          <div className="min-w-[200px] flex-1">
            <label htmlFor={`${id}-pw`} className="sr-only">
              {label}
            </label>
            <input
              id={`${id}-pw`}
              type="password"
              autoComplete="off"
              autoFocus
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="Password"
              className="h-11 w-full rounded-sm border border-line bg-surface px-4 text-[15px] text-ink caret-violet placeholder:text-ink-3 focus:border-violet-line focus:shadow-[0_0_0_3px_rgb(106_61_240/0.22)] focus:outline-none"
            />
          </div>
        ) : (
          <div className="min-w-[220px] flex-1">
            <Field
              id={`${id}-pw`}
              label={label}
              type="password"
              autoComplete="off"
              autoFocus
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          </div>
        )}
        <div className="flex gap-2">
          {onCancel && (
            <Button
              type="button"
              variant="quiet"
              onClick={onCancel}
              disabled={busy}
            >
              Cancel
            </Button>
          )}
          <Button
            type="submit"
            variant={inBanner ? "primary" : "quiet"}
            size={inBanner ? "sm" : "md"}
            loading={busy}
            disabled={!password || !server}
          >
            Reconnect
          </Button>
        </div>
      </div>
      {error && (
        <p
          role="alert"
          className="rounded-sm bg-danger-bg px-4 py-3 text-sm text-danger"
        >
          {error}
        </p>
      )}
    </form>
  );
}
