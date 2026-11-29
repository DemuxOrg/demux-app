"use client";

/**
 * Signing in to an inbox over IMAP: any provider other than Google and Microsoft
 * (theme.md §8, 1b). The backend signs in before it saves anything, so a wrong password
 * or server is reported here, never discovered later by a failed build.
 *
 * - `ImapForm` (the create page), two steps like a mail app: the email, then (once the
 *   backend found the mail server, app/mail/discovery.py) what that inbox needs: its
 *   provider's button (Gmail, Outlook, or a company domain on Google Workspace or
 *   Microsoft 365), an app password (with the link to make one), a password, or nothing
 *   Demux can read (Proton, Tuta, a forwarding service). The server stays one line with
 *   "Change"; its fields open by themselves only when nothing was found.
 * - `ImapReconnect` (profile row, workspace banner): the password only; the server and
 *   username stay the ones the workspace already reads.
 */
import { ArrowRight, ArrowUpRight } from "lucide-react";
import { type FormEvent, useId, useRef, useState } from "react";
import { Button } from "@/components/ui/Button";
import { Field } from "@/components/ui/Field";
import {
  api,
  ApiError,
  handleAuthError,
  type ImapSettings,
  type Mailbox,
  type MailProvider,
  type Me,
} from "@/lib/api";
import { PROVIDERS } from "@/lib/mail";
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

const NOTE = "rounded-sm px-4 py-3 text-sm";
const TEXT_BUTTON = "shrink-0 rounded font-medium text-ink hover:underline";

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
  const [step, setStep] = useState<"email" | "signin">("email");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [settings, setSettings] = useState<ImapSettings | null>(null);
  const [host, setHost] = useState("");
  const [port, setPort] = useState(993);
  const [security, setSecurity] = useState<Security>("ssl");
  const [username, setUsername] = useState("");
  const [editing, setEditing] = useState(false); // the server fields are shown
  const [passwordInstead, setPasswordInstead] = useState(false); // skip the button
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const looked = useRef(""); // the address `settings` is for

  /** Step 1: find the mail server for the address (once per address). */
  async function find(e: FormEvent) {
    e.preventDefault();
    setError(null);
    const value = email.trim();
    if (!ADDRESS.test(value)) {
      setError("Enter the inbox's email address.");
      return;
    }
    if (looked.current !== value) {
      setBusy(true);
      try {
        const found = await api.imapSettings(value);
        setSettings(found);
        setHost(found.server?.host ?? "");
        setPort(found.server?.port ?? 993);
        setSecurity(found.server?.security ?? "ssl");
        const login = found.server?.username ?? "";
        setUsername(login.toLowerCase() === value.toLowerCase() ? "" : login);
        setEditing(!found.verified); // a guess: let them check it
      } catch (err) {
        if (handleAuthError(err)) return;
        if (err instanceof ApiError && err.status === 429) {
          setError(err.message);
          return;
        }
        setSettings(null); // the lookup failed: they enter the server themselves
        setHost(`imap.${value.split("@")[1].toLowerCase()}`);
        setPort(993);
        setSecurity("ssl");
        setUsername("");
        setEditing(true);
      } finally {
        setBusy(false);
      }
      looked.current = value;
      setPasswordInstead(false);
    }
    setStep("signin");
  }

  /** Step 2: sign in (the backend checks the password before saving the inbox). */
  async function connect(e: FormEvent) {
    e.preventDefault();
    setError(null);
    if (!host.trim()) {
      setEditing(true);
      setError("Enter your mail server, like imap.example.com.");
      return;
    }
    setBusy(true);
    try {
      onConnected(
        await api.connectImap({
          email: email.trim(),
          password,
          host: host.trim(),
          port,
          security,
          username: username.trim(),
        }),
      );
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

  const alert = error && (
    <p role="alert" className={`${NOTE} bg-danger-bg text-danger`}>
      {error}
    </p>
  );

  if (step === "email")
    return (
      <form onSubmit={find} className="flex flex-col gap-4" noValidate>
        {alert}
        <Field
          id={`${id}-email`}
          label="Email"
          type="email"
          autoComplete="off"
          spellCheck={false}
          autoFocus
          value={email}
          onChange={(e) => {
            setEmail(e.target.value);
            setError(null);
          }}
          placeholder="you@example.com"
          required
        />
        <Button
          type="submit"
          loading={busy}
          disabled={!email.trim()}
          className="mt-1 w-full justify-center"
        >
          Continue
          <ArrowRight
            size={18}
            strokeWidth={2.2}
            aria-hidden
            className="dmx-nudge"
          />
        </Button>
        <div className="flex justify-center">
          <Button
            type="button"
            variant="quiet"
            onClick={onBack}
            disabled={busy}
          >
            Back
          </Button>
        </div>
      </form>
    );

  const login = settings?.login ?? "password";
  const oauth =
    settings?.oauth && providers.includes(settings.oauth)
      ? settings.oauth
      : null;
  const viaButton = !!oauth && !passwordInstead;
  const nothing =
    login === "unsupported" ||
    (login === "oauth" && !oauth) ||
    !!(settings && !settings.server);
  const domain = email.trim().split("@")[1]?.toLowerCase() ?? "";
  const notFound = settings && !settings.verified;

  return (
    <form onSubmit={connect} className="flex flex-col gap-4" noValidate>
      {alert}
      <p className="flex min-w-0 items-center gap-2 text-[15px] font-medium text-ink">
        <span className="truncate">{email.trim()}</span>
        <button
          type="button"
          onClick={() => {
            setError(null);
            setStep("email");
          }}
          className={`${TEXT_BUTTON} text-[13px]`}
        >
          Change
        </button>
      </p>
      {viaButton && oauth ? (
        <div className="flex flex-col gap-3">
          <p className="text-[15px] text-ink-2">
            Your inbox is on {settings?.provider_name ?? PROVIDERS[oauth].label}
            . Connect it with {PROVIDERS[oauth].company}.
          </p>
          <ProviderButton provider={oauth} />
          {login === "app_password" && (
            <p className="text-center text-[13px] text-ink-3">
              <button
                type="button"
                onClick={() => setPasswordInstead(true)}
                className={TEXT_BUTTON}
              >
                Use an app password instead
              </button>
            </p>
          )}
        </div>
      ) : nothing ? (
        settings?.note && (
          <p className={`${NOTE} bg-surface-2 text-ink-2`}>{settings.note}</p>
        )
      ) : (
        <>
          {notFound ? (
            <p className={`${NOTE} bg-surface-2 text-ink-2`}>
              {settings?.note ??
                `We couldn't find the mail server for ${domain}. Your provider's help pages list it as the IMAP server.`}
            </p>
          ) : (
            settings?.note && (
              <p className={`${NOTE} bg-violet-soft text-violet-ink`}>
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
            )
          )}
          <Field
            id={`${id}-password`}
            label={login === "app_password" ? "App password" : "Password"}
            type="password"
            autoComplete="off"
            autoFocus
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
          />
          {!editing ? (
            <p className="flex min-h-6 items-center gap-2 text-[13px] text-ink-3">
              <span className="truncate">
                Server: {host} · {port} · {SECURITY_LABEL[security]}
              </span>
              <button
                type="button"
                onClick={() => setEditing(true)}
                className={TEXT_BUTTON}
              >
                Change
              </button>
            </p>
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
            disabled={!password}
            className="mt-1 w-full justify-center"
          >
            Connect
          </Button>
        </>
      )}
      <div className="flex justify-center">
        <Button
          type="button"
          variant="quiet"
          onClick={() => {
            setError(null);
            setStep("email");
          }}
          disabled={busy}
        >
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
