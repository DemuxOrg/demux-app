"use client";

/**
 * Create (`/workspaces/new`, theme.md §8.1–8.2).
 *
 * Inboxes belong to the account, Gmail, Outlook or both, and each workspace reads one of
 * them. Step "connect" (no inbox yet, typically right after sign-up) shows a card with
 * one button per provider the server can connect; the provider sends the user back here
 * (`?mail=connected` or `?error=…`). Step "prompt": "Hello, first name", "What do you
 * want to track?", the prompt card, then which inbox it reads: with one inbox, a line
 * naming it (and a link to connect the other provider); with both, the inbox picker,
 * where the user picks exactly one for each workspace (nothing selected at first, Build
 * disabled until then), and how many of the month's 5 new workspaces are left. Build
 * creates the workspace reading that inbox and opens it in the same area. With both
 * workspaces used, or the month's 5 created, the prompt is disabled and a card says why
 * (the monthly one points at support@usedemux.com). Steps change inside a transition so they slide calmly (StepTransition).
 */
import { ArrowRight, Lock, Mail } from "lucide-react";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { LogoMark } from "@/components/brand/Logo";
import { ProviderMark } from "@/components/brand/ProviderMark";
import { StepTransition } from "@/components/motion/PageTransition";
import { Reveal, RevealText } from "@/components/motion/Reveal";
import { MAX_WORKSPACES, useShell } from "@/components/shell/AppShell";
import { Button } from "@/components/ui/Button";
import { Spinner } from "@/components/ui/Spinner";
import {
  api,
  ApiError,
  handleAuthError,
  type Mailbox,
  type MailProvider,
} from "@/lib/api";
import {
  connectMailUrl,
  mailboxFor,
  PROVIDERS,
  readable,
  useMailReturn,
} from "@/lib/mail";
import { allowanceLine, resetDay, SUPPORT_EMAIL } from "@/lib/allowance";
import { PromptCard } from "./PromptCard";
import { workspacePath } from "@/lib/workspaceUrl";

const RELOAD_CODES = [
  "mail_not_connected",
  "reconnect_required",
  "choose_inbox",
  "monthly_limit_reached",
];

export function CreateWorkspace() {
  const router = useRouter();
  const { me, workspaces, loadError, reload } = useShell();
  const { error: oauthError } = useMailReturn();
  const [error, setError] = useState<string | null>(null);
  const [choosing, setChoosing] = useState(false); // dev: "Connect an inbox"
  // With both inboxes connected: the one this workspace reads, picked for each build.
  const [picked, setPicked] = useState<MailProvider | null>(null);
  const [nudge, setNudge] = useState(false); // Build tried before picking
  const built = useRef(false);

  // `cacheComponents` keeps this page alive, hidden, after Build opens the workspace:
  // forget the pick as it is hidden, so the next workspace asks again (like PromptCard).
  useEffect(
    () => () => {
      if (!built.current) return;
      built.current = false;
      setPicked(null);
      setNudge(false);
    },
    [],
  );

  const mailboxes = me?.mailboxes ?? [];
  const both = mailboxes.length > 1;
  const provider = both ? picked : (mailboxes[0]?.provider ?? null);
  const mailbox = mailboxFor(mailboxes, provider);
  // Dev only: without an inbox, a workspace reads the sample mailbox.
  const sample = mailboxes.length === 0 && !!me?.sample_mailbox;
  const canBuild = sample || (!!mailbox && readable(mailbox));

  async function build(prompt: string): Promise<boolean> {
    setError(null);
    try {
      const ws = await api.createWorkspace(prompt, provider ?? undefined);
      built.current = true;
      void reload(); // the drawer lists it right away
      router.push(workspacePath(ws));
      return true;
    } catch (e) {
      if (handleAuthError(e)) return false;
      if (e instanceof ApiError && RELOAD_CODES.includes(e.code))
        await reload(); // the inboxes changed meanwhile
      setError(
        e instanceof ApiError
          ? e.message
          : "Couldn't start the build. Try again.",
      );
      return false;
    }
  }

  const ready = me !== null && workspaces !== null;
  const full = (workspaces?.length ?? 0) >= MAX_WORKSPACES;
  const allowance = me?.new_workspaces ?? null;
  const spent = !!allowance && allowance.remaining === 0; // the month's 5 are used
  const blocked = full || spent;
  const step = !ready
    ? "loading"
    : !blocked && (choosing || (mailboxes.length === 0 && !sample))
      ? "connect"
      : "prompt";
  const problem = error ?? oauthError ?? loadError;

  return (
    <main className="flex min-h-dvh flex-col items-center px-4 pb-16">
      <StepTransition stepKey={step}>
        {step === "loading" ? (
          <div className="grid flex-1 place-items-center" aria-label="Loading">
            {/* Delayed so a fast load never flashes a spinner. */}
            <Reveal delay={250}>
              <Spinner size={28} />
            </Reveal>
          </div>
        ) : step === "connect" ? (
          <div className="flex w-full flex-1 items-center justify-center pt-20 pb-16">
            <ConnectCard
              providers={me?.mail_providers ?? []}
              error={problem}
              onBack={sample ? () => setChoosing(false) : undefined}
            />
          </div>
        ) : (
          <div className="flex w-full flex-col items-center gap-6 pt-[clamp(88px,20vh,220px)]">
            <div className="flex flex-col items-center gap-3 text-center">
              <RevealText
                text={me?.first_name ? `Hello, ${me.first_name}` : "Hello"}
                className="text-[clamp(32px,3.4vw,46px)] leading-[1.06] font-medium tracking-[-0.035em]"
              />
              <Reveal
                as="p"
                index={2}
                className="text-[22px] leading-[1.3] font-medium tracking-[-0.02em] text-ink-on-sky"
              >
                What do you want to track?
              </Reveal>
            </div>
            <Reveal index={3} className="w-full max-w-[760px]">
              <PromptCard
                disabled={blocked}
                blocked={!canBuild}
                onBlocked={() => setNudge(true)}
                onBuild={build}
              />
            </Reveal>
            {full ? (
              <LimitCard title="Workspace limit reached">
                You can have {MAX_WORKSPACES} workspaces. Delete one to create a
                new one.
              </LimitCard>
            ) : spent && allowance ? (
              <LimitCard
                title={`You've created ${allowance.limit} workspaces this month`}
              >
                You can create new ones again on {resetDay(allowance)}. Need one
                sooner? Email{" "}
                <a
                  href={`mailto:${SUPPORT_EMAIL}`}
                  className="font-medium text-violet hover:text-violet-ink hover:underline"
                >
                  {SUPPORT_EMAIL}
                </a>
                .
              </LimitCard>
            ) : (
              <Reveal
                index={4}
                className="-mt-1 flex flex-col items-center gap-3 text-center text-[13px] text-ink-on-sky"
              >
                {both ? (
                  <InboxPicker
                    mailboxes={mailboxes}
                    value={picked}
                    nudge={nudge}
                    onChange={(p) => {
                      setPicked(p);
                      setNudge(false);
                      setError(null);
                    }}
                  />
                ) : sample ? (
                  <SampleLine onConnect={() => setChoosing(true)} />
                ) : (
                  mailbox && (
                    <InboxLine
                      mailbox={mailbox}
                      other={(me?.mail_providers ?? []).find(
                        (p) => p !== mailbox.provider,
                      )}
                    />
                  )
                )}
                {allowance && (
                  <p className="flex items-center gap-2 tabular">
                    <span
                      aria-hidden
                      className="size-1.5 shrink-0 rounded-full bg-violet"
                    />
                    {allowanceLine(allowance)}
                  </p>
                )}
                <p className="flex items-center gap-2">
                  <Lock size={14} aria-hidden /> Read-only. Demux never sends or
                  changes an email.
                </p>
              </Reveal>
            )}
            {problem && (
              <p
                role="alert"
                className="w-full max-w-[760px] rounded-lg bg-danger-bg px-5 py-3 text-sm text-danger"
              >
                {problem}
              </p>
            )}
          </div>
        )}
      </StepTransition>
    </main>
  );
}

/** Why the prompt is disabled: both workspaces used, or the month's allowance. */
function LimitCard({
  title,
  children,
}: {
  title: string;
  children: React.ReactNode;
}) {
  return (
    <Reveal
      index={4}
      className="w-full max-w-[760px] rounded-[20px] bg-surface px-5 py-4 shadow-panel"
    >
      <div role="status">
        <p className="text-[15px] font-semibold text-ink">{title}</p>
        <p className="mt-1 text-sm text-ink-2">{children}</p>
      </div>
    </Reveal>
  );
}

/** "Reading [address]", or that it needs reconnecting. */
function Reading({ mailbox }: { mailbox: Mailbox }) {
  const label = PROVIDERS[mailbox.provider].label;
  if (!readable(mailbox))
    return (
      <p className="flex max-w-full items-center gap-2">
        <ProviderMark provider={mailbox.provider} size={14} />
        <span className="truncate">{label} needs reconnecting</span>
        <span aria-hidden>·</span>
        <TextLink href={connectMailUrl(mailbox.provider, { next: "new" })}>
          Reconnect {label}
        </TextLink>
      </p>
    );
  return (
    <p className="flex max-w-full items-center gap-2">
      <ProviderMark provider={mailbox.provider} size={14} />
      <span className="truncate">Reading {mailbox.email}</span>
    </p>
  );
}

/** One inbox connected: nothing to choose. Offers the other provider. */
function InboxLine({
  mailbox,
  other,
}: {
  mailbox: Mailbox;
  other?: MailProvider;
}) {
  if (!readable(mailbox) || !other) return <Reading mailbox={mailbox} />;
  return (
    <p className="flex max-w-full items-center gap-2">
      <ProviderMark provider={mailbox.provider} size={14} />
      <span className="truncate">Reading {mailbox.email}</span>
      <span aria-hidden>·</span>
      <TextLink href={connectMailUrl(other, { next: "new" })}>
        Connect {PROVIDERS[other].label}
      </TextLink>
    </p>
  );
}

/** Dev only: no inbox, so the workspace reads the sample mailbox. */
function SampleLine({ onConnect }: { onConnect: () => void }) {
  return (
    <p className="flex max-w-full items-center gap-2">
      <Mail size={14} aria-hidden className="shrink-0" />
      <span className="truncate">Reading the sample mailbox</span>
      <span aria-hidden>·</span>
      <button
        type="button"
        onClick={onConnect}
        className="shrink-0 rounded font-medium text-ink hover:underline"
      >
        Connect an inbox
      </button>
    </p>
  );
}

function TextLink({
  href,
  children,
}: {
  href: string;
  children: React.ReactNode;
}) {
  return (
    <a
      href={href}
      className="shrink-0 rounded font-medium text-ink hover:underline"
    >
      {children}
    </a>
  );
}

/**
 * Both inboxes connected: the user picks the one this workspace reads (theme.md §8.2).
 * A radio group drawn as a segmented control on sky; nothing is selected at first.
 */
function InboxPicker({
  mailboxes,
  value,
  nudge,
  onChange,
}: {
  mailboxes: Mailbox[];
  value: MailProvider | null;
  nudge: boolean;
  onChange: (p: MailProvider) => void;
}) {
  const refs = useRef<(HTMLButtonElement | null)[]>([]);
  const picked = mailboxes.find((m) => m.provider === value) ?? null;
  const current = Math.max(
    0,
    mailboxes.findIndex((m) => m.provider === value),
  );

  function onKeyDown(e: React.KeyboardEvent) {
    const step =
      e.key === "ArrowRight" || e.key === "ArrowDown"
        ? 1
        : e.key === "ArrowLeft" || e.key === "ArrowUp"
          ? -1
          : 0;
    if (!step) return;
    e.preventDefault();
    const i = (current + step + mailboxes.length) % mailboxes.length;
    onChange(mailboxes[i].provider);
    refs.current[i]?.focus();
  }

  return (
    <div className="flex flex-col items-center gap-2">
      <div
        role="radiogroup"
        aria-label="Inbox this workspace reads"
        onKeyDown={onKeyDown}
        className="inline-flex gap-1 rounded-full bg-white/50 p-1"
      >
        {mailboxes.map((m, i) => {
          const checked = m.provider === value;
          return (
            <button
              key={m.provider}
              ref={(el) => {
                refs.current[i] = el;
              }}
              type="button"
              role="radio"
              aria-checked={checked}
              tabIndex={i === current ? 0 : -1}
              title={m.email}
              onClick={() => onChange(m.provider)}
              className={`inline-flex h-[38px] items-center gap-2 rounded-full px-4 text-sm font-medium whitespace-nowrap transition-[background-color,color,box-shadow] duration-150 ease-dmx focus-visible:ring-[3px] focus-visible:ring-violet/25 ${
                checked
                  ? "bg-white text-ink shadow-pill"
                  : "text-ink-2 hover:text-ink"
              }`}
            >
              <ProviderMark provider={m.provider} size={14} />
              {PROVIDERS[m.provider].label}
            </button>
          );
        })}
      </div>
      {picked ? (
        <Reading mailbox={picked} />
      ) : (
        <p
          aria-live="polite"
          className={
            nudge ? "font-medium text-ink transition-colors" : undefined
          }
        >
          Choose the inbox this workspace reads.
        </p>
      )}
    </div>
  );
}

/** One idea: connect an inbox (it can differ from the login). */
function ConnectCard({
  providers,
  error,
  onBack,
}: {
  providers: MailProvider[];
  error: string | null;
  onBack?: () => void;
}) {
  return (
    <Reveal
      as="section"
      className="flex w-full max-w-[520px] flex-col gap-6 rounded-2xl bg-surface px-7 pt-9 pb-7 shadow-float sm:px-9"
    >
      <LogoMark size={56} className="animate-dmx-breathe" />
      <div className="flex flex-col gap-3">
        <RevealText
          text="Connect your inbox"
          delay={120}
          className="text-[30px] leading-[1.1] font-medium tracking-[-0.03em]"
        />
        <Reveal as="p" index={3} className="text-base text-ink-2">
          Demux reads Gmail, Outlook or both. Connect one now; you can add the
          other later. It can be a different account from the one you signed in
          with.
        </Reveal>
      </div>
      {error && (
        <p
          role="alert"
          className="rounded-sm bg-danger-bg px-4 py-3 text-sm text-danger"
        >
          {error}
        </p>
      )}
      <Reveal index={4} className="flex flex-col gap-[10px]">
        {providers.length === 0 ? (
          <p className="rounded-sm bg-surface-2 px-4 py-3 text-sm text-ink-2">
            Inbox connection isn&apos;t set up on this server yet.
          </p>
        ) : (
          providers.map((p) => <ProviderButton key={p} provider={p} />)
        )}
      </Reveal>
      <Reveal index={5} className="flex flex-col items-center gap-4">
        {onBack && (
          <Button variant="quiet" onClick={onBack}>
            Back
          </Button>
        )}
        <p className="flex items-center gap-2 text-[13px] text-ink-3">
          <Lock size={14} aria-hidden /> Read-only. Demux never sends or changes
          an email.
        </p>
      </Reveal>
    </Reveal>
  );
}

/** A provider choice (theme.md §8.1): white pill, provider mark, nudging arrow. */
function ProviderButton({ provider }: { provider: MailProvider }) {
  return (
    <a
      href={connectMailUrl(provider, { next: "new" })}
      className="group inline-flex h-12 w-full items-center justify-center gap-3 rounded-full border border-line bg-surface px-[22px] text-base font-medium text-ink transition-[background-color,transform] duration-150 ease-dmx hover:bg-surface-2 focus-visible:ring-[3px] focus-visible:ring-violet/25 active:scale-[0.98]"
    >
      <ProviderMark provider={provider} />
      Continue with {PROVIDERS[provider].company}
      <ArrowRight
        size={18}
        strokeWidth={2.2}
        aria-hidden
        className="dmx-nudge"
      />
    </a>
  );
}
