/**
 * Login (server only): better-auth with a 6-digit emailed code, and a password.
 *
 * - Sign in takes no password: the email, then a code (`emailOtp` type "sign-in"). The
 *   password is the fallback for when the code can't be emailed (theme.md §8.0): a
 *   failed send answers 503 `CODE_NOT_SENT` (the after hook below), and the login page
 *   then offers it. Every code is sent before the request answers, so a failure is
 *   known: sign-up and a resent verification code answer `CODE_NOT_SENT` too (the
 *   account exists; the page asks to resend) instead of a silent success.
 * - "Resend code" sends the same code again while it is valid (`resendStrategy`), so a
 *   first email that arrives late still works.
 * - One account per email: a sign-up for an email that already has an account is
 *   refused with `USER_ALREADY_EXISTS` (the before hook). better-auth's own answer is a
 *   fake success, so the address can't be probed, which looked like a second account.
 *   Sign-up is limited to paying customers, so saying so gives little away. Asking for
 *   a sign-in code for an unknown email says so too (`USER_NOT_FOUND`).
 * - Sign up asks for first name, last name, email and password (`additionalFields`:
 *   `firstName` / `lastName` → `first_name` / `last_name`, which greet the user and are
 *   editable on the profile page through the backend's PATCH /me).
 * - Only an email with access may sign up: a Stripe subscription or reserved trial, free
 *   access from /admin/access, or ADMIN_EMAILS. `databaseHooks.user.create.before` asks
 *   the API (`assertSignupAllowed`, lib/access.ts) before any row is written, whatever
 *   the path that creates the user. The email-code plugin cannot create users.
 * - Sign up creates an unverified user and emails a code (valid 10 minutes). Entering
 *   the code verifies the email and signs the user in. Unverified users cannot sign in
 *   with their password: trying sends a fresh code. Signing in with a code verifies the
 *   email, and better-auth then drops a password set before it was proven.
 * - Tables live in the shared Postgres and are created by the backend's Alembic
 *   migrations (`backend/app/models/auth.py`), not by better-auth. The field maps below
 *   point better-auth's camelCase names at our snake_case columns; better-auth checks the
 *   schema on first use.
 * - Sessions are an httpOnly cookie `demux.session_token`, which the FastAPI backend
 *   resolves itself (`backend/app/auth/session.py`). Gmail tokens never touch this code.
 */
import "server-only";
import { betterAuth } from "better-auth";
import { APIError, createAuthMiddleware } from "better-auth/api";
import { nextCookies } from "better-auth/next-js";
import { emailOTP } from "better-auth/plugins";
import { Pool } from "pg";
import { assertSignupAllowed } from "./access";
import { OTP_MINUTES, reason, sendOtpEmail } from "./email";

const timestamps = {
  createdAt: "created_at",
  updatedAt: "updated_at",
} as const;
const cookieDomain = process.env.AUTH_COOKIE_DOMAIN;

const SEND_CODE = "/email-otp/send-verification-otp";

/** Codes that couldn't be emailed during the current request: address → when. */
const unsent = new Map<string, number>();

/** Whether a code for this address failed to send just now (and forget it). */
function takeUnsent(email: string): boolean {
  const at = unsent.get(email);
  unsent.delete(email);
  // An entry no after hook took (another path) must not fail a later request.
  return at !== undefined && Date.now() - at < 120_000;
}

function bodyEmail(body: unknown): string {
  const email = (body as { email?: unknown } | undefined)?.email;
  return typeof email === "string" ? email.trim().toLowerCase() : "";
}

function bodyType(body: unknown): unknown {
  return (body as { type?: unknown } | undefined)?.type;
}

export const auth = betterAuth({
  appName: "Demux",
  secret: process.env.BETTER_AUTH_SECRET,
  baseURL: process.env.BETTER_AUTH_URL,
  database: new Pool({ connectionString: process.env.AUTH_DATABASE_URL }),

  user: {
    modelName: "users",
    fields: { emailVerified: "email_verified", ...timestamps },
    additionalFields: {
      firstName: {
        type: "string",
        required: true,
        input: true,
        fieldName: "first_name",
      },
      lastName: {
        type: "string",
        required: true,
        input: true,
        fieldName: "last_name",
      },
    },
  },
  session: {
    modelName: "auth_sessions",
    fields: {
      userId: "user_id",
      expiresAt: "expires_at",
      ipAddress: "ip_address",
      userAgent: "user_agent",
      ...timestamps,
    },
    expiresIn: 60 * 60 * 24 * 30, // 30 days
    updateAge: 60 * 60 * 24, // refreshed at most daily
  },
  account: {
    modelName: "auth_accounts",
    fields: {
      userId: "user_id",
      accountId: "account_id",
      providerId: "provider_id",
      accessToken: "access_token",
      refreshToken: "refresh_token",
      idToken: "id_token",
      accessTokenExpiresAt: "access_token_expires_at",
      refreshTokenExpiresAt: "refresh_token_expires_at",
      ...timestamps,
    },
  },
  verification: {
    modelName: "auth_verifications",
    fields: { expiresAt: "expires_at", ...timestamps },
  },

  hooks: {
    before: createAuthMiddleware(async (ctx) => {
      const email = bodyEmail(ctx.body);
      if (!email) return;
      if (ctx.path === "/sign-up/email") {
        if (await ctx.context.internalAdapter.findUserByEmail(email))
          throw new APIError("UNPROCESSABLE_ENTITY", {
            code: "USER_ALREADY_EXISTS",
            message: "There's already an account with this email.",
          });
      } else if (ctx.path === SEND_CODE && bodyType(ctx.body) === "sign-in") {
        if (!(await ctx.context.internalAdapter.findUserByEmail(email)))
          throw new APIError("BAD_REQUEST", {
            code: "USER_NOT_FOUND",
            message: "There's no Demux account for this email.",
          });
      }
    }),
    after: createAuthMiddleware(async (ctx) => {
      const email = bodyEmail(ctx.body);
      if (!email || !takeUnsent(email)) return;
      // better-auth reports success even when the email failed: say so. (A password
      // sign-in of an unverified account already answers EMAIL_NOT_VERIFIED, and the
      // page offers "Resend code".)
      if (ctx.path === SEND_CODE || ctx.path === "/sign-up/email")
        throw new APIError("SERVICE_UNAVAILABLE", {
          code: "CODE_NOT_SENT",
          message: "We couldn't send a code just now.",
        });
    }),
  },

  databaseHooks: {
    user: {
      create: {
        // Paying customers, free access and admins only (see lib/access.ts).
        before: async (user) => {
          await assertSignupAllowed(user.email);
        },
      },
    },
  },

  emailAndPassword: {
    enabled: true,
    requireEmailVerification: true,
    minPasswordLength: 8,
  },
  emailVerification: {
    sendOnSignIn: true,
    autoSignInAfterVerification: true,
  },

  plugins: [
    emailOTP({
      otpLength: 6,
      expiresIn: OTP_MINUTES * 60,
      allowedAttempts: 5,
      resendStrategy: "reuse", // a resend repeats the valid code: a late email still works
      sendVerificationOnSignUp: true,
      overrideDefaultEmailVerification: true,
      disableSignUp: true, // accounts are created only by email + password sign-up
      async sendVerificationOTP({ email, otp, type }) {
        // Awaited, so the after hook can report a failed email.
        try {
          await sendOtpEmail(email, otp, type);
        } catch (e) {
          console.error(`${type} code email failed: ${reason(e)}`);
          unsent.set(email.trim().toLowerCase(), Date.now());
        }
      },
    }),
    nextCookies(), // keep last: lets server actions set the session cookie
  ],

  advanced: {
    cookiePrefix: "demux", // read by the backend: demux.session_token
    database: { generateId: "uuid" },
    ...(cookieDomain
      ? { crossSubDomainCookies: { enabled: true, domain: cookieDomain } }
      : {}),
  },
});
