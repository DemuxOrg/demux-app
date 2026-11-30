"use client";

/**
 * Profile (`/profile`, theme.md §8.5): first and last name (saved with PATCH /me; the
 * create page greets the user with the first name), the sign-in email, and the inboxes
 * connected to the account, Gmail and/or Outlook (one row per provider): connect,
 * reconnect (the provider sends the user back here; the same account while a workspace
 * reads it) or disconnect (asks first, inline, when workspaces read it: they stay but
 * stop updating until that provider is connected again).
 */
import { Check, Lock } from "lucide-react";
import { useState } from "react";
import { Reveal, RevealText } from "@/components/motion/Reveal";
import { useShell } from "@/components/shell/AppShell";
import { Button, ButtonLink } from "@/components/ui/Button";
import { Field } from "@/components/ui/Field";
import { Spinner } from "@/components/ui/Spinner";
import { ProviderMark } from "@/components/brand/ProviderMark";
import {
  api,
  ApiError,
  handleAuthError,
  type Mailbox,
  type MailProvider,
  type Me,
} from "@/lib/api";
import {
  connectMailUrl,
  mailboxFor,
  PROVIDERS,
  readable,
  useMailReturn,
  type MailReturn,
} from "@/lib/mail";

const card = "rounded-xl bg-surface px-6 py-6 shadow-panel sm:px-7";

export function ProfileScreen() {
  const { me } = useShell();
  const mail = useMailReturn();

  return (
    <main className="px-4 pt-[clamp(80px,12vh,128px)] pb-16">
      <div className="mx-auto flex w-full max-w-[640px] flex-col gap-6">
        <div className="flex flex-col gap-2 px-1">
          <RevealText
            text="Profile"
            className="text-[30px] leading-[1.1] font-medium tracking-[-0.03em]"
          />
          <Reveal as="p" index={1} className="text-base text-ink-on-sky">
            Your name and the inboxes Demux reads.
          </Reveal>
        </div>
        {me ? (
          <>
            <Reveal index={2}>
              <NameCard me={me} />
            </Reveal>
            <Reveal index={3}>
              <AccountCard me={me} />
            </Reveal>
            <Reveal index={4}>
              <InboxesCard me={me} mail={mail} />
            </Reveal>
          </>
        ) : (
          <div className="grid place-items-center py-16" aria-label="Loading">
            <Reveal delay={250}>
              <Spinner size={28} />
            </Reveal>
          </div>
        )}
      </div>
    </main>
  );
}

function NameCard({ me }: { me: Me }) {
  const { reload } = useShell();
  const [first, setFirst] = useState(me.first_name);
  const [last, setLast] = useState(me.last_name);
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const changed =
    first.trim() !== me.first_name || last.trim() !== me.last_name;
  const valid = !!first.trim() && !!last.trim();

  async function save(e: React.FormEvent) {
    e.preventDefault();
    if (!changed || !valid || busy) return;
    setBusy(true);
    setError(null);
    try {
      await api.updateMe({ first_name: first.trim(), last_name: last.trim() });
      await reload(); // the sidebar and the greeting use the new name
      setSaved(true);
    } catch (err) {
      if (!handleAuthError(err))
        setError(
          err instanceof ApiError
            ? err.message
            : "Couldn't save your name. Try again.",
        );
    } finally {
      setBusy(false);
    }
  }

  function edit(set: (v: string) => void) {
    return (e: React.ChangeEvent<HTMLInputElement>) => {
      set(e.target.value);
      setSaved(false);
    };
  }

  return (
    <form onSubmit={save} className={`${card} flex flex-col gap-5`}>
      <div className="flex flex-col gap-1">
        <h2 className="text-[15px] font-semibold">Your name</h2>
        <p className="text-[13px] text-ink-3">
          Demux greets you by your first name.
        </p>
      </div>
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
        <Field
          id="profile-first-name"
          label="First name"
          autoComplete="given-name"
          required
          maxLength={100}
          value={first}
          onChange={edit(setFirst)}
        />
        <Field
          id="profile-last-name"
          label="Last name"
          autoComplete="family-name"
          required
          maxLength={100}
          value={last}
          onChange={edit(setLast)}
        />
      </div>
      {error && (
        <p
          role="alert"
          className="rounded-sm bg-danger-bg px-4 py-3 text-sm text-danger"
        >
          {error}
        </p>
      )}
      <div className="flex items-center justify-end gap-3">
        <p
          role="status"
          className={`flex items-center gap-1.5 text-[13px] text-violet-ink transition-opacity duration-200 ease-dmx ${saved ? "opacity-100" : "opacity-0"}`}
        >
          {saved && (
            <>
              <Check size={14} strokeWidth={2.4} aria-hidden /> Saved
            </>
          )}
        </p>
        <Button
          type="submit"
          size="sm"
          loading={busy}
          disabled={!changed || !valid}
        >
          Save
        </Button>
      </div>
    </form>
  );
}

function AccountCard({ me }: { me: Me }) {
  return (
    <section className={`${card} flex flex-col`} aria-labelledby="account">
      <h2 id="account" className="text-[15px] font-semibold">
        Account
      </h2>
      <dl className="mt-2 flex flex-col">
        <div className="flex flex-col gap-1 pt-4">
          <dt className="text-[13px] text-ink-3">Sign-in email</dt>
          <dd className="truncate text-[15px] font-medium">{me.email}</dd>
        </div>
      </dl>
    </section>
  );
}

/** The inboxes connected to the account: one row per provider (theme.md §8.5). */
function InboxesCard({ me, mail }: { me: Me; mail: MailReturn }) {
  const providers = (["gmail", "outlook"] as const).filter(
    (p) =>
      me.mail_providers.includes(p) ||
      me.mailboxes.some((m) => m.provider === p),
  );
  return (
    <section className={`${card} flex flex-col`} aria-labelledby="inboxes">
      <h2 id="inboxes" className="text-[15px] font-semibold">
        Inboxes
      </h2>
      <p className="mt-1 text-[13px] text-ink-3">
        Connect Gmail, Outlook or both. Each workspace reads one of them.
      </p>
      {providers.length === 0 ? (
        <p className="py-4 text-sm text-ink-2">
          Inbox connection isn&apos;t set up on this server yet.
        </p>
      ) : (
        <ul className="mt-2 flex flex-col divide-y divide-line-soft">
          {providers.map((p) => {
            const m = mailboxFor(me.mailboxes, p);
            return m ? (
              <InboxRow
                key={p}
                mailbox={m}
                justConnected={mail.connected && mail.provider === p}
              />
            ) : (
              <MissingRow key={p} provider={p} />
            );
          })}
        </ul>
      )}
      {mail.error && (
        <p
          role="alert"
          className="mb-3 rounded-sm bg-danger-bg px-4 py-3 text-sm text-danger"
        >
          {mail.error}
        </p>
      )}
      <p className="flex items-center gap-2 border-t border-line-soft pt-4 text-[13px] text-ink-3">
        <Lock size={14} aria-hidden /> Read-only. Demux never sends or changes
        an email.
      </p>
    </section>
  );
}

/** "A", "A and B", "A, B and C". */
function names(list: string[]): string {
  return list.length < 2
    ? (list[0] ?? "")
    : `${list.slice(0, -1).join(", ")} and ${list[list.length - 1]}`;
}

/** A provider the server can connect, not connected yet. */
function MissingRow({ provider }: { provider: MailProvider }) {
  return (
    <li className="flex items-center gap-4 py-4">
      <ProviderMark provider={provider} />
      <div className="flex min-w-0 flex-1 flex-col gap-0.5">
        <p className="truncate text-[15px] font-medium">
          {PROVIDERS[provider].label}
        </p>
        <p className="text-[13px] text-ink-3">Not connected</p>
      </div>
      <ButtonLink
        href={connectMailUrl(provider, { next: "profile" })}
        external
        variant="quiet"
      >
        Connect
      </ButtonLink>
    </li>
  );
}

function InboxRow({
  mailbox: m,
  justConnected,
}: {
  mailbox: Mailbox;
  justConnected: boolean;
}) {
  const { reload } = useShell();
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const label = PROVIDERS[m.provider].label;
  const used = m.workspace_names;

  async function disconnect() {
    setBusy(true);
    setError(null);
    try {
      await api.disconnectMailbox(m.id);
      await reload(); // the sidebar, the create page and the workspaces follow
      setConfirming(false);
    } catch (err) {
      if (!handleAuthError(err))
        setError(
          err instanceof ApiError
            ? err.message
            : `Couldn't disconnect ${label}. Try again.`,
        );
    } finally {
      setBusy(false);
    }
  }

  return (
    <li className="flex flex-wrap items-center gap-x-4 gap-y-3 py-4">
      <ProviderMark provider={m.provider} />
      <div className="flex min-w-0 flex-1 flex-col gap-0.5">
        <p className="truncate text-[15px] font-medium">{m.email}</p>
        <p className="truncate text-[13px] text-ink-3">
          {used.length ? `Read by ${names(used)}` : "No workspace reads it yet"}
        </p>
        {m.needs_reconnect ? (
          <p className="text-[13px] text-danger">Needs reconnecting</p>
        ) : (
          justConnected && (
            <p className="flex items-center gap-1.5 text-[13px] text-violet-ink">
              <Check size={14} strokeWidth={2.4} aria-hidden /> Connected
            </p>
          )
        )}
      </div>
      {confirming ? (
        <div className="flex w-full flex-wrap items-center justify-end gap-3">
          <p className="mr-auto text-[13px] text-ink-2">
            Disconnect {m.email}? {names(used)}{" "}
            {used.length > 1 ? "stop" : "stops"} updating until you connect{" "}
            {label} again.
          </p>
          <Button
            variant="quiet"
            disabled={busy}
            onClick={() => setConfirming(false)}
          >
            Cancel
          </Button>
          <Button
            variant="quiet"
            loading={busy}
            onClick={disconnect}
            className="text-danger hover:text-danger"
          >
            Disconnect
          </Button>
        </div>
      ) : (
        <div className="flex flex-wrap gap-2">
          {!readable(m) && (
            <ButtonLink
              href={connectMailUrl(m.provider, { next: "profile" })}
              external
              variant="quiet"
            >
              Reconnect
            </ButtonLink>
          )}
          <Button
            variant="quiet"
            loading={busy}
            onClick={used.length ? () => setConfirming(true) : disconnect}
          >
            Disconnect
          </Button>
        </div>
      )}
      {error && (
        <p
          role="alert"
          className="w-full rounded-sm bg-danger-bg px-4 py-3 text-sm text-danger"
        >
          {error}
        </p>
      )}
    </li>
  );
}
