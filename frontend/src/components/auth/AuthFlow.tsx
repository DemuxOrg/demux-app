"use client";

/**
 * Sign in with an emailed code, or create an account (theme.md §8.0).
 *
 * - Sign in: the email only → a 6-digit code by email → the code signs in. No password.
 *   An email without an account is told so (and offered sign-up).
 * - The password is the fallback for when email fails: Demux couldn't send the code
 *   (`CODE_NOT_SENT`, then it opens at once), or, once the resend cooldown is over,
 *   a quiet "Code not arriving? Use your password" under the code. It stays out of the
 *   way so the code remains the way in. An account whose email was never verified gets
 *   a verification code instead.
 * - Create account: first name, last name, email + password → better-auth creates an
 *   unverified user and emails a code → "Check your email" → the right code verifies
 *   the email and signs in. One account per email: a taken email is refused. If the
 *   code couldn't be emailed (`CODE_NOT_SENT`), the account exists all the same: the
 *   code step opens with "Resend code" ready.
 * - "Resend code" sends the same code again while it is valid, so a late first email
 *   still works.
 * - Only an email with access can create an account (a subscription, free access or an
 *   admin; lib/access.ts). A refused email gets a link to join the beta on the landing
 *   page's pricing card (there is no free trial).
 *   `/login?mode=sign-up` opens on Create your account (linked from the landing page).
 * The sign-in email can differ from the inboxes (Gmail or Outlook) connected later.
 */
import { ArrowRight, Eye, EyeOff, Lock } from "lucide-react";
import { startTransition, useEffect, useState } from "react";
import { LogoMark } from "@/components/brand/Logo";
import { StepTransition } from "@/components/motion/PageTransition";
import { Reveal, RevealText } from "@/components/motion/Reveal";
import { Button } from "@/components/ui/Button";
import { Field } from "@/components/ui/Field";
import { api, ApiError, LANDING_URL } from "@/lib/api";
import { authClient } from "@/lib/auth-client";
import { CODE_LENGTH, CodeInput } from "./CodeInput";

type Mode = "sign-in" | "sign-up";
/** "start": the email (sign in) or the sign-up form; "password": the fallback. */
type Step = "start" | "password" | "code";
/** What the code does: sign in, or verify a new account's email. */
type CodeKind = "sign-in" | "email-verification";
/** A link the error note ends with. */
type ErrorLink = "subscribe" | "sign-up" | "sign-in" | null;

const RESEND_AFTER_S = 30;
const CODE_NOT_SENT =
  "We couldn't send a code just now. Sign in with your password instead.";

const MESSAGES: Record<string, string> = {
  INVALID_EMAIL_OR_PASSWORD: "That email and password don't match.",
  INVALID_EMAIL: "Enter a valid email address.",
  USER_NOT_FOUND: "There's no Demux account for this email.",
  USER_ALREADY_EXISTS: "There's already an account with this email.",
  USER_ALREADY_EXISTS_USE_ANOTHER_EMAIL:
    "There's already an account with this email.",
  PASSWORD_TOO_SHORT: "Use at least 8 characters for your password.",
  PASSWORD_TOO_LONG: "That password is too long.",
  INVALID_OTP: "That code isn't right. Check the latest email from Demux.",
  OTP_EXPIRED: "That code expired. Send a new one.",
  TOO_MANY_ATTEMPTS: "Too many tries with this code. Send a new one.",
  CODE_NOT_SENT:
    "We couldn't send the code just now. Try Resend code in a moment.",
  SUBSCRIPTION_REQUIRED:
    "There's no Demux subscription for this email. Use the email you subscribed with, or subscribe first.",
};

const LINKS: Record<string, ErrorLink> = {
  SUBSCRIPTION_REQUIRED: "subscribe",
  USER_NOT_FOUND: "sign-up",
  USER_ALREADY_EXISTS: "sign-in",
  USER_ALREADY_EXISTS_USE_ANOTHER_EMAIL: "sign-in",
};

type AuthError = { code?: string; message?: string; status?: number };

function message(error: AuthError): string {
  if (error.status === 429)
    return "Too many attempts. Wait a minute, then try again.";
  return (
    (error.code && MESSAGES[error.code]) ||
    error.message ||
    "Something went wrong. Try again."
  );
}

/**
 * Full page load into the app after the session changes. A client navigation would
 * reuse routes Next kept mounted (cacheComponents) with the previous session's state.
 */
function enterApp() {
  window.location.replace("/workspaces");
}

const titleClass = "text-[30px] leading-[1.1] font-medium tracking-[-0.03em]";
const textLink =
  "rounded font-medium text-violet hover:text-violet-ink hover:underline";

export function AuthFlow() {
  const [mode, setMode] = useState<Mode>("sign-in");
  const [step, setStep] = useState<Step>("start");
  const [codeKind, setCodeKind] = useState<CodeKind>("sign-in");
  const [firstName, setFirstName] = useState("");
  const [lastName, setLastName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [errorLink, setErrorLink] = useState<ErrorLink>(null);
  const [resendIn, setResendIn] = useState(0);
  const [notice, setNotice] = useState<string | null>(null);

  // Already signed in (e.g. back button): go straight to the workspaces. Otherwise
  // `?mode=sign-up` (the landing page's "Create your account" link) opens on sign-up.
  // The API decides, not better-auth alone: the app sends a 401 from the API here, so
  // trusting better-auth's session would bounce between /login and /workspaces forever
  // whenever the two disagree (cookie not reaching the API, BETTER_AUTH_SECRET mismatch,
  // unverified email). A session the API refuses is signed out instead.
  useEffect(() => {
    authClient.getSession().then(async ({ data }) => {
      if (data?.session) {
        try {
          await api.me();
          enterApp();
          return;
        } catch (e) {
          if (e instanceof ApiError && e.status === 401) {
            await authClient.signOut().catch(() => undefined);
            setError(
              "Your session couldn't be confirmed. Please sign in again.",
            );
          }
          return; // any other error (API down, …): stay here rather than loop
        }
      }
      if (new URLSearchParams(window.location.search).get("mode") === "sign-up")
        setMode("sign-up");
    });
  }, []);

  useEffect(() => {
    if (resendIn <= 0) return;
    const t = setTimeout(() => setResendIn((s) => s - 1), 1000);
    return () => clearTimeout(t);
  }, [resendIn]);

  const address = email.trim().toLowerCase();

  function clearMessages() {
    setError(null);
    setErrorLink(null);
    setNotice(null);
  }

  function fail(e: AuthError) {
    setError(message(e));
    setErrorLink((e.code && LINKS[e.code]) || null);
  }

  function goTo(next: Step, note: string | null = null) {
    clearMessages();
    setNotice(note);
    startTransition(() => setStep(next));
  }

  function switchMode(next: Mode) {
    clearMessages();
    setPassword("");
    setMode(next);
    startTransition(() => setStep("start"));
  }

  function toCodeStep(kind: CodeKind, sent = true) {
    setCode("");
    setCodeKind(kind);
    setResendIn(sent ? RESEND_AFTER_S : 0);
    goTo("code");
  }

  /** Email a sign-in code. False when it couldn't be sent (then: the password). */
  async function sendSignInCode(): Promise<boolean> {
    const { error } = await authClient.emailOtp.sendVerificationOtp({
      email: address,
      type: "sign-in",
    });
    if (!error) return true;
    if (error.code === "CODE_NOT_SENT") goTo("password", CODE_NOT_SENT);
    else fail(error);
    return false;
  }

  async function submitEmail(e: React.FormEvent) {
    e.preventDefault();
    if (!address || busy) return;
    setBusy(true);
    clearMessages();
    const sent = await sendSignInCode();
    setBusy(false);
    if (sent) toCodeStep("sign-in");
  }

  async function submitSignUp(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    clearMessages();
    const first = firstName.trim();
    const last = lastName.trim();
    const { error } = await authClient.signUp.email({
      email: address,
      password,
      name: `${first} ${last}`,
      firstName: first,
      lastName: last,
    });
    setBusy(false);
    if (error?.code === "CODE_NOT_SENT") {
      // The account was created; only the email failed.
      toCodeStep("email-verification", false);
      fail(error);
      return;
    }
    if (error) {
      fail(error);
      return;
    }
    toCodeStep("email-verification");
  }

  async function submitPassword(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    clearMessages();
    const { error } = await authClient.signIn.email({
      email: address,
      password,
    });
    if (error) {
      setBusy(false);
      // Never verified: better-auth sent a verification code.
      if (error.code === "EMAIL_NOT_VERIFIED") toCodeStep("email-verification");
      else fail(error);
      return;
    }
    enterApp();
  }

  async function verify(value = code) {
    if (value.length !== CODE_LENGTH || busy) return;
    setBusy(true);
    setError(null);
    const { error } =
      codeKind === "sign-in"
        ? await authClient.signIn.emailOtp({ email: address, otp: value })
        : await authClient.emailOtp.verifyEmail({ email: address, otp: value });
    if (error) {
      setBusy(false);
      fail(error);
      return;
    }
    enterApp();
  }

  async function resend() {
    clearMessages();
    setResendIn(RESEND_AFTER_S);
    if (codeKind === "sign-in") {
      if (!(await sendSignInCode())) return;
    } else {
      const { error } = await authClient.emailOtp.sendVerificationOtp({
        email: address,
        type: "email-verification",
      });
      if (error) {
        fail(error);
        return;
      }
    }
    setCode("");
    setNotice(
      "We sent your code again. If it isn't in your inbox, check spam.",
    );
  }

  async function codeInstead() {
    setBusy(true);
    clearMessages();
    const sent = await sendSignInCode();
    setBusy(false);
    if (sent) toCodeStep("sign-in");
  }

  const errorNote = error && (
    <p
      role="alert"
      className="rounded-sm bg-danger-bg px-4 py-3 text-sm text-danger"
    >
      {error}
      {errorLink === "subscribe" && (
        <>
          {" "}
          <a
            href={`${LANDING_URL.replace(/\/$/, "")}/#pricing`}
            className={`${textLink} underline`}
          >
            Join the beta at usedemux.com
          </a>
        </>
      )}
      {(errorLink === "sign-up" || errorLink === "sign-in") && (
        <>
          {" "}
          <button
            type="button"
            onClick={() =>
              switchMode(errorLink === "sign-up" ? "sign-up" : "sign-in")
            }
            className={`${textLink} underline`}
          >
            {errorLink === "sign-up" ? "Create an account" : "Sign in"}
          </button>
        </>
      )}
    </p>
  );

  const noticeNote = notice && !error && (
    <p
      role="status"
      className="rounded-sm bg-violet-soft px-4 py-3 text-sm text-violet-ink"
    >
      {notice}
    </p>
  );

  const passwordField = (
    <Field
      id="password"
      label="Password"
      type={showPassword ? "text" : "password"}
      autoComplete={mode === "sign-up" ? "new-password" : "current-password"}
      required
      minLength={8}
      value={password}
      onChange={(e) => setPassword(e.target.value)}
      hint={mode === "sign-up" ? "At least 8 characters." : undefined}
      trailing={
        <button
          type="button"
          onClick={() => setShowPassword((s) => !s)}
          aria-label={showPassword ? "Hide password" : "Show password"}
          className="grid size-11 place-items-center rounded-full text-ink-3 transition-colors hover:bg-surface-2 hover:text-ink"
        >
          {showPassword ? (
            <EyeOff size={18} aria-hidden />
          ) : (
            <Eye size={18} aria-hidden />
          )}
        </button>
      }
    />
  );

  const emailField = (
    <Field
      id="email"
      label="Email"
      type="email"
      autoComplete="email"
      required
      value={email}
      onChange={(e) => setEmail(e.target.value)}
      placeholder="you@company.com"
    />
  );

  const arrow = (
    <ArrowRight size={18} strokeWidth={2.2} aria-hidden className="dmx-nudge" />
  );

  const switchLine = (
    <p className="text-center text-sm text-ink-2">
      {mode === "sign-up" ? "Already have an account? " : "New to Demux? "}
      <button
        type="button"
        onClick={() => switchMode(mode === "sign-up" ? "sign-in" : "sign-up")}
        className={textLink}
      >
        {mode === "sign-up" ? "Sign in" : "Create an account"}
      </button>
    </p>
  );

  let card: React.ReactNode;
  if (step === "code") {
    card = (
      <form
        onSubmit={(e) => {
          e.preventDefault();
          verify();
        }}
        className="flex flex-col gap-6"
      >
        <Heading
          title="Check your email"
          text={
            <>
              We sent a 6-digit code to{" "}
              <span className="font-medium break-words text-ink">
                {email.trim()}
              </span>
              . It expires in 10 minutes.
            </>
          }
        />
        <CodeInput
          value={code}
          onChange={(v) => {
            setCode(v);
            if (error) setError(null);
          }}
          onComplete={verify}
          invalid={!!error}
          disabled={busy}
        />
        {errorNote}
        {noticeNote}
        <div className="flex flex-col gap-4">
          <Button
            type="submit"
            loading={busy}
            disabled={code.length !== CODE_LENGTH}
            className="w-full"
          >
            {codeKind === "sign-in" ? "Sign in" : "Verify"}
          </Button>
          <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
            <button
              type="button"
              onClick={resend}
              disabled={resendIn > 0}
              className={`${textLink} tabular disabled:cursor-not-allowed disabled:text-ink-3 disabled:no-underline`}
            >
              {resendIn > 0 ? `Resend code in ${resendIn}s` : "Resend code"}
            </button>
            <button
              type="button"
              onClick={() => goTo("start")}
              className="rounded text-ink-2 hover:text-ink hover:underline"
            >
              Use a different email
            </button>
          </div>
          {/* The fallback stays out of the way until the user has waited a while. */}
          {codeKind === "sign-in" && resendIn === 0 && (
            <p className="animate-dmx-rise text-center text-[13px] text-ink-3">
              Code not arriving?{" "}
              <button
                type="button"
                onClick={() => {
                  setPassword("");
                  goTo("password");
                }}
                className="rounded text-ink-2 hover:text-ink hover:underline"
              >
                Use your password
              </button>
            </p>
          )}
        </div>
      </form>
    );
  } else if (step === "password") {
    card = (
      <form onSubmit={submitPassword} className="flex flex-col gap-6">
        <Heading title="Sign in with your password" />
        {noticeNote}
        <div className="flex flex-col gap-4">
          <div className="flex items-center justify-between gap-3">
            <p className="min-w-0 truncate text-[15px] font-medium">
              {email.trim()}
            </p>
            <button
              type="button"
              onClick={() => goTo("start")}
              className="shrink-0 rounded text-sm text-ink-2 hover:text-ink hover:underline"
            >
              Change
            </button>
          </div>
          {passwordField}
        </div>
        {errorNote}
        <div className="flex flex-col gap-4">
          <Button
            type="submit"
            loading={busy}
            disabled={!password}
            className="w-full"
          >
            Sign in
            {arrow}
          </Button>
          <Button
            type="button"
            variant="quiet"
            disabled={busy}
            onClick={codeInstead}
          >
            Email me a code instead
          </Button>
        </div>
      </form>
    );
  } else if (mode === "sign-up") {
    card = (
      <form onSubmit={submitSignUp} className="flex flex-col gap-6" noValidate>
        <Heading
          key="sign-up"
          title="Create your account"
          text="Use the email you subscribed or were invited with. It doesn't have to be the inbox you'll connect."
        />
        <div className="flex flex-col gap-4">
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <Field
              id="first-name"
              label="First name"
              autoComplete="given-name"
              required
              maxLength={100}
              value={firstName}
              onChange={(e) => setFirstName(e.target.value)}
            />
            <Field
              id="last-name"
              label="Last name"
              autoComplete="family-name"
              required
              maxLength={100}
              value={lastName}
              onChange={(e) => setLastName(e.target.value)}
            />
          </div>
          {emailField}
          {passwordField}
        </div>
        {errorNote}
        <div className="flex flex-col gap-4">
          <Button
            type="submit"
            loading={busy}
            disabled={
              !address ||
              password.length < 8 ||
              !firstName.trim() ||
              !lastName.trim()
            }
            className="w-full"
          >
            Create account
            {arrow}
          </Button>
          {switchLine}
        </div>
      </form>
    );
  } else {
    card = (
      <form onSubmit={submitEmail} className="flex flex-col gap-6" noValidate>
        <Heading
          key="sign-in"
          title="Sign in to Demux"
          text="Enter your email and we'll send you a sign-in code."
        />
        {emailField}
        {errorNote}
        <div className="flex flex-col gap-4">
          <Button
            type="submit"
            loading={busy}
            disabled={!address}
            className="w-full"
          >
            Continue
            {arrow}
          </Button>
          {switchLine}
        </div>
      </form>
    );
  }

  return (
    <div className="w-full max-w-[440px]">
      <StepTransition stepKey={step === "start" ? mode : step}>
        <Reveal>
          <section className="rounded-2xl bg-surface px-7 pt-8 pb-7 shadow-float sm:px-9 sm:pt-9">
            {card}
          </section>
        </Reveal>
      </StepTransition>
      <Reveal
        as="p"
        index={4}
        className="mt-5 flex items-center justify-center gap-2 text-[13px] text-ink-on-sky"
      >
        <Lock size={14} aria-hidden /> Read-only. Demux never sends or changes
        an email.
      </Reveal>
    </div>
  );
}

function Heading({ title, text }: { title: string; text?: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-4">
      <LogoMark size={46} />
      <div className="flex flex-col gap-2">
        <RevealText text={title} delay={160} className={titleClass} />
        {text && <p className="text-base text-ink-2">{text}</p>}
      </div>
    </div>
  );
}
