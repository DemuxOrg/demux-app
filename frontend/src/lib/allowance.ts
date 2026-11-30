/**
 * The monthly allowance of new workspaces (theme.md §8.2): 5 per calendar month (UTC),
 * deleted ones included. The backend counts it (`Me.new_workspaces`) and refuses the
 * sixth with `monthly_limit_reached`.
 */
import type { NewWorkspaces } from "./api";

export const SUPPORT_EMAIL = "support@usedemux.com";

/** "3 of 5 new workspaces left this month", or that none are left. */
export function allowanceLine(a: NewWorkspaces): string {
  return a.remaining > 0
    ? `${a.remaining} of ${a.limit} new workspaces left this month`
    : "No new workspaces left this month";
}

/** When the count starts over, e.g. "December 1" (the 1st, UTC). */
export function resetDay(a: NewWorkspaces): string {
  return new Date(a.resets_at).toLocaleDateString("en-US", {
    month: "long",
    day: "numeric",
    timeZone: "UTC",
  });
}
