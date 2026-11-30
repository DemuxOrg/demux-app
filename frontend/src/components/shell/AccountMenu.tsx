"use client";

/**
 * Account row at the bottom of the sidebar (theme.md §7.13), like Claude's: avatar, name
 * and login email. It opens a card above itself with the login email, the inboxes its
 * workspaces read (Gmail or Outlook, one each), how many workspaces are in use, Profile
 * (edit name, manage inboxes) and Log out.
 * Closes on outside click and Escape (Escape here doesn't also close the sidebar).
 */
import {
  ChevronRight,
  ChevronsUpDown,
  LogOut,
  Mail,
  UserRound,
  ChartColumn,
} from "lucide-react";
import Link from "next/link";
import { useEffect, useId, useRef, useState } from "react";
import { allowanceLine } from "@/lib/allowance";
import type { Mailbox, Me } from "@/lib/api";
import { readable } from "@/lib/mail";
import { authClient } from "@/lib/auth-client";
import { Spinner } from "@/components/ui/Spinner";
import { MAX_WORKSPACES, useShell } from "./AppShell";

/** "Rana Haddad"; accounts created before names were asked fall back to the email. */
export function displayName(me: Me): string {
  return (
    `${me.first_name} ${me.last_name}`.trim() ||
    me.name ||
    me.email.split("@")[0]
  );
}

async function signOut() {
  await authClient.signOut().catch(() => undefined);
  // Full page load, not router.replace: with cacheComponents, Next keeps visited routes
  // mounted (hidden) with their state, so a client navigation would bring this
  // signed-out session's screens back after the next sign-in.
  window.location.replace("/login");
}

export function AccountMenu({ onNavigate }: { onNavigate: () => void }) {
  const { me, workspaces } = useShell();
  const [open, setOpen] = useState(false);
  const [leaving, setLeaving] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const cardId = useId();

  useEffect(() => {
    if (!open) return;
    const onDown = (e: PointerEvent) => {
      if (!ref.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("pointerdown", onDown);
    return () => document.removeEventListener("pointerdown", onDown);
  }, [open]);

  if (!me)
    return (
      <div className="flex items-center gap-3 px-2 py-2" aria-hidden>
        <span className="size-9 rounded-full bg-surface-2" />
        <span className="h-3 w-28 rounded-full bg-surface-2" />
      </div>
    );

  const name = displayName(me);
  const initial = name.charAt(0).toUpperCase();

  return (
    <div
      ref={ref}
      className="relative"
      onKeyDown={(e) => {
        if (e.key !== "Escape" || !open) return;
        e.stopPropagation();
        setOpen(false);
        triggerRef.current?.focus();
      }}
    >
      {open && (
        <div
          id={cardId}
          role="dialog"
          aria-label="Account"
          className="absolute inset-x-0 bottom-full z-10 mb-2 origin-bottom animate-dmx-pop-up rounded-lg border border-line bg-surface p-2 shadow-panel"
        >
          <div className="px-3 pt-2 pb-3">
            <p className="text-[13px] text-ink-3">Signed in as</p>
            <p className="truncate text-[15px] font-semibold">{me.email}</p>
          </div>
          <div className="flex flex-col gap-2 border-t border-line-soft px-3 py-3 text-[13px] text-ink-2">
            <p className="flex items-center gap-2">
              <Mail size={14} aria-hidden className="shrink-0" />
              <span className="truncate">{inboxLine(me.mailboxes)}</span>
            </p>
            {workspaces && (
              <p className="tabular">
                {workspaces.length} of {MAX_WORKSPACES} workspaces
              </p>
            )}
            <p
              className={`tabular ${me.new_workspaces.remaining === 0 ? "text-danger" : ""}`}
            >
              {allowanceLine(me.new_workspaces)}
            </p>
          </div>
          <div className="border-t border-line-soft pt-1">
            <Link
              href="/profile"
              onClick={() => {
                setOpen(false);
                onNavigate();
              }}
              className="group flex h-11 items-center gap-3 rounded-sm px-3 text-sm font-medium text-ink-2 transition-colors duration-150 ease-dmx hover:bg-surface-2 hover:text-ink"
            >
              <UserRound size={16} aria-hidden />
              <span className="flex-1">Profile</span>
              <ChevronRight
                size={16}
                aria-hidden
                className="dmx-nudge text-ink-3"
              />
            </Link>
            {me.is_admin && (
              <Link
                href="/admin"
                onClick={() => {
                  setOpen(false);
                  onNavigate();
                }}
                className="group flex h-11 items-center gap-3 rounded-sm px-3 text-sm font-medium text-ink-2 transition-colors duration-150 ease-dmx hover:bg-surface-2 hover:text-ink"
              >
                <ChartColumn size={16} aria-hidden />
                <span className="flex-1">Admin</span>
                <ChevronRight
                  size={16}
                  aria-hidden
                  className="dmx-nudge text-ink-3"
                />
              </Link>
            )}
            <button
              type="button"
              onClick={() => {
                setLeaving(true);
                void signOut();
              }}
              disabled={leaving}
              className="flex h-11 w-full items-center gap-3 rounded-sm px-3 text-left text-sm font-medium text-ink-2 transition-colors duration-150 ease-dmx hover:bg-surface-2 hover:text-ink disabled:opacity-40"
            >
              {leaving ? (
                <Spinner size={16} />
              ) : (
                <LogOut size={16} aria-hidden />
              )}
              Log out
            </button>
          </div>
        </div>
      )}
      <button
        ref={triggerRef}
        type="button"
        aria-expanded={open}
        aria-controls={cardId}
        onClick={() => setOpen((o) => !o)}
        className="flex w-full items-center gap-3 rounded-lg px-2 py-2 text-left transition-colors duration-150 ease-dmx hover:bg-surface-2 aria-expanded:bg-surface-2"
      >
        <span className="grid size-9 shrink-0 place-items-center rounded-full bg-violet-soft text-[15px] font-semibold text-violet-ink">
          {initial}
        </span>
        <span className="min-w-0 flex-1">
          <span className="block truncate text-sm font-semibold text-ink">
            {name}
          </span>
          <span className="block truncate text-[13px] text-ink-3">
            {me.email}
          </span>
        </span>
        <ChevronsUpDown size={16} aria-hidden className="shrink-0 text-ink-3" />
      </button>
    </div>
  );
}

/** theme.md §7.13: the inboxes connected to the account. */
function inboxLine(mailboxes: Mailbox[]): string {
  if (mailboxes.some((m) => !readable(m))) return "An inbox needs reconnecting";
  const read = mailboxes.map((m) => m.email);
  if (read.length === 0) return "No inbox connected";
  if (read.length === 1) return `Reading ${read[0]}`;
  return `Reading ${read.length} inboxes`;
}
