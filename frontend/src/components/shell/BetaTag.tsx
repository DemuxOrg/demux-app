/**
 * The "Beta" tag after the sidebar's lockup (theme.md §7.13), shown while the server
 * runs with `IS_BETA=true`. A server component: the variable is read at request time
 * (`connection()`), so turning it on or off takes a restart, not a rebuild. Rendered
 * inside a Suspense boundary by the signed-in layout and handed to the sidebar.
 */
import { connection } from "next/server";

export function isBeta(): boolean {
  return ["1", "true", "yes", "on"].includes(
    (process.env.IS_BETA ?? "").trim().toLowerCase(),
  );
}

export async function BetaTag() {
  await connection();
  if (!isBeta()) return null;
  return (
    <span className="inline-flex h-5 items-center rounded-full bg-violet-soft px-2 text-[11px] font-semibold tracking-[0.02em] text-violet-ink">
      Beta
    </span>
  );
}
