/**
 * Workspace URLs: `/workspaces/<name>-<short_id>`, e.g. `/workspaces/job-applications-k3x9p2ab`.
 *
 * Only the short id finds the workspace (the API accepts it in place of the UUID); the
 * name before it is for people and may be stale after a rename. The workspace page
 * swaps a stale or old (UUID) URL for the current one once the workspace has loaded.
 */

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const MAX_SLUG = 40;

/** "Job Applications — 2026!" → "job-applications-2026" (empty when nothing is left). */
export function slugify(name: string): string {
  const slug = name
    .normalize("NFKD")
    .replace(/[̀-ͯ]/g, "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "");
  if (slug.length <= MAX_SLUG) return slug;
  const cut = slug.slice(0, MAX_SLUG);
  const lastDash = cut.lastIndexOf("-");
  return (lastDash > 10 ? cut.slice(0, lastDash) : cut).replace(/-+$/, "");
}

/** The page of a workspace (append `/app` for the app alone). */
export function workspacePath(w: { name: string; short_id: string }): string {
  const slug = slugify(w.name);
  return `/workspaces/${slug ? `${slug}-${w.short_id}` : w.short_id}`;
}

/** What the API is called with for a URL segment: the short id at its end, or an old link's UUID. */
export function workspaceRef(segment: string): string {
  const s = decodeURIComponent(segment);
  if (UUID.test(s)) return s;
  return s.slice(s.lastIndexOf("-") + 1);
}
