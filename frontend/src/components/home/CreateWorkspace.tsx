"use client";

/**
 * Create (`/workspaces/new`, theme.md §8.1–8.2).
 *
 * Every workspace reads its own inbox, Gmail or Outlook, so each new one starts with
 * one: step "connect" shows a card with one button per provider the server can connect
 * while no inbox waits for the next workspace (or the user chose "Use another inbox").
 * The provider sends the user back here (`?mail=connected` or `?error=…`). Step
 * "prompt": "Hello, first name" (the name given at sign-up), "What do you want to
 * track?", the prompt card and the inbox line (which inbox it will read). Build creates
 * the workspace with that inbox and opens it in the same area. Steps change inside a
 * transition so they slide calmly (StepTransition).
 */
import { ArrowRight, Lock, Mail } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";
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
  nextMailbox,
  PROVIDERS,
  readable,
  useMailReturn,
} from "@/lib/mail";
import { PromptCard } from "./PromptCard";
import { workspacePath } from "@/lib/workspaceUrl";

export function CreateWorkspace() {
  const router = useRouter();
  const { me, workspaces, loadError, reload } = useShell();
  const { error: oauthError } = useMailReturn();
  const [error, setError] = useState<string | null>(null);
  const [choosing, setChoosing] = useState(false); // "Use another inbox"

  async function build(prompt: string): Promise<boolean> {
    setError(null);
    try {
      const ws = await api.createWorkspace(prompt);
      void reload(); // the drawer lists it right away
      router.push(workspacePath(ws));
      return true;
    } catch (e) {
      if (handleAuthError(e)) return false;
      if (
        e instanceof ApiError &&
        (e.code === "mail_not_connected" || e.code === "reconnect_required")
      )
        await reload(); // back to the connect step
      setError(
        e instanceof ApiError
          ? e.message
          : "Couldn't start the build. Try again.",
      );
      return false;
    }
  }

  const ready = me !== null && workspaces !== null;
  const next = me ? nextMailbox(me.mailboxes) : null;
  const full = (workspaces?.length ?? 0) >= MAX_WORKSPACES;
  // Dev only: without an inbox, a workspace reads the sample mailbox.
  const canBuild = next ? readable(next) : !!me?.sample_mailbox;
  const step = !ready
    ? "loading"
    : !full && (choosing || !canBuild)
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
              onBack={canBuild ? () => setChoosing(false) : undefined}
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
              <PromptCard disabled={full} onBuild={build} />
            </Reveal>
            {full ? (
              <Reveal
                index={4}
                className="w-full max-w-[760px] rounded-[20px] bg-surface px-5 py-4 shadow-panel"
              >
                <div role="status">
                  <p className="text-[15px] font-semibold text-ink">
                    Workspace limit reached
                  </p>
                  <p className="mt-1 text-sm text-ink-2">
                    You can have {MAX_WORKSPACES} workspaces. Delete one to
                    create a new one.
                  </p>
                </div>
              </Reveal>
            ) : (
              <Reveal
                index={4}
                className="-mt-1 flex flex-col items-center gap-2 text-center text-[13px] text-ink-on-sky"
              >
                <InboxLine mailbox={next} onChange={() => setChoosing(true)} />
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

/** Which inbox the new workspace will read, and a way to pick another. */
function InboxLine({
  mailbox,
  onChange,
}: {
  mailbox: Mailbox | null;
  onChange: () => void;
}) {
  return (
    <p className="flex max-w-full items-center gap-2">
      {mailbox ? (
        <ProviderMark provider={mailbox.provider} size={14} />
      ) : (
        <Mail size={14} aria-hidden className="shrink-0" />
      )}
      <span className="truncate">
        Reading {mailbox ? mailbox.email : "the sample mailbox"}
      </span>
      <span aria-hidden>·</span>
      <button
        type="button"
        onClick={onChange}
        className="shrink-0 rounded font-medium text-ink hover:underline"
      >
        {mailbox ? "Use another inbox" : "Connect an inbox"}
      </button>
    </p>
  );
}

/** One idea: connect the inbox this workspace reads (it can differ from the login). */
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
          text="Connect an inbox"
          delay={120}
          className="text-[30px] leading-[1.1] font-medium tracking-[-0.03em]"
        />
        <Reveal as="p" index={3} className="text-base text-ink-2">
          This workspace reads one inbox, Gmail or Outlook. It can be a
          different account from the one you signed in with, and from your other
          workspace&apos;s.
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
