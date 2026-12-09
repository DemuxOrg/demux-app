/**
 * Typed API client.
 *
 * Responsible for every HTTP call from the browser to the backend: a thin `fetch`
 * wrapper that prefixes NEXT_PUBLIC_API_URL, sends the better-auth session cookie
 * (`credentials: "include"`; the backend resolves it), and turns the backend's `{ error: { code, message } }`
 * format into a thrown `ApiError`. Types come from `api-types.ts` (generated).
 */
import type { components } from "./api-types";

type S = components["schemas"];
export type Me = S["Me"];
export type Mailbox = S["MailboxRead"];
export type MailProvider = Mailbox["provider"];
export type Access = S["AccessInfo"];
export type NewWorkspaces = S["NewWorkspaces"];
export type MeUpdate = S["MeUpdate"];
export type WorkspaceSummary = S["WorkspaceSummary"];
export type WorkspaceDetail = S["WorkspaceDetail"];
export type WorkspacePulse = S["WorkspacePulse"];
export type WorkspaceStatus = WorkspaceSummary["status"];
export type RunRead = S["RunRead"];
export type RunEvent = S["RunEvent"];
export type ChangeRead = S["ChangeRead"];
export type AppDoc = S["AppDoc"];
export type DataDoc = S["DataDoc"];
export type GuideDoc = S["GuideDoc"];
export type AppShell = S["AppShell"];
export type PaletteInfo = S["PaletteInfo"];
export type PaletteId = PaletteInfo["id"];
export type ActiveRun = S["ActiveRun"];
export type SetupState = S["SetupState"];
export type SetupQuestion = S["SetupQuestion"];
export type SetupUpdate = S["SetupUpdate"];
export type AppRuntime = AppDoc["runtime"];
export type AdminOverview = S["AdminOverview"];
export type AdminUserRow = S["AdminUserRow"];
export type AdminUserDetail = S["AdminUserDetail"];
export type AdminAllowance = S["AdminAllowance"];
export type AdminWorkspace = S["AdminWorkspace"];
export type AdminWorkspaceDetail = S["AdminWorkspaceDetail"];
export type AdminRun = S["AdminRun"];
export type AdminRunDetail = S["AdminRunDetail"];
export type AdminTimelineEntry = S["AdminTimelineEntry"];
export type AdminLLMCall = S["AdminLLMCall"];
export type DemoInboxState = S["DemoInboxState"];
export type DemoSeedRead = S["DemoSeedRead"];
export type AdminAccessState = S["AdminAccessState"];
export type AdminGrant = S["AdminGrant"];
export type AdminGrantCreate = S["AdminGrantCreate"];
export type AdminCustomer = S["AdminCustomer"];
export type EvalsState = S["EvalsState"];
export type EvalRunRow = S["EvalRunRow"];
export type EvalRunDetail = S["EvalRunDetail"];
export type EvalScenarioResult = S["EvalScenarioResult"];
export type EvalParts = S["EvalParts"];
export type AdminRange = 7 | 30 | 90;

export const API_URL =
  process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";
/** The marketing site, where people subscribe. */
export const LANDING_URL =
  process.env.NEXT_PUBLIC_LANDING_URL || "https://www.usedemux.com";

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
  ) {
    super(message);
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_URL}/api/v1${path}`, {
    // Fresh by default; a caller may choose otherwise (the app shell revalidates).
    cache: "no-store",
    ...init,
    credentials: "include",
    // Only requests with a body declare one: a GET with a JSON Content-Type is not a
    // "simple" cross-origin request, so the browser would send a preflight OPTIONS first.
    headers: init?.body
      ? { "Content-Type": "application/json", ...init.headers }
      : init?.headers,
  });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new ApiError(
      response.status,
      body?.error?.code ?? "unknown_error",
      body?.error?.message ?? response.statusText,
    );
  }
  return response.status === 204 ? (undefined as T) : response.json();
}

const post = <T>(path: string, body?: unknown) =>
  request<T>(path, {
    method: "POST",
    body: body === undefined ? undefined : JSON.stringify(body),
  });

/** A thread id "Open email" accepts: Gmail's (hex) or an Outlook conversation's (base64). */
export const THREAD_ID = /^[A-Za-z0-9+/=_-]{8,512}$/;

export const api = {
  health: () => request<{ status: string; db: string }>("/health"),
  me: () => request<Me>("/me"),
  updateMe: (body: MeUpdate) =>
    request<Me>("/me", { method: "PATCH", body: JSON.stringify(body) }),
  /** Forget one inbox's tokens (a waiting one is removed; a workspace's pauses syncing). */
  disconnectMailbox: (id: string) =>
    request<Me>(`/me/mailboxes/${id}`, { method: "DELETE" }),
  /** Re-read the user's subscription from Stripe ("I've subscribed, check again"). */
  refreshAccess: () => post<Me>("/me/access/refresh"),
  // ~600 KB gzipped: the browser keeps it and revalidates it with its ETag (a 304).
  appShell: (runtime: AppRuntime = "v1") =>
    request<AppShell>(`/app-shell?runtime=${runtime}`, { cache: "no-cache" }),
  listWorkspaces: () => request<WorkspaceSummary[]>("/workspaces"),
  /** `mailProvider`: which connected inbox it reads; required when both are connected. */
  createWorkspace: (prompt: string, mailProvider?: MailProvider) =>
    post<WorkspaceSummary>("/workspaces", {
      prompt,
      mail_provider: mailProvider ?? null,
    }),
  getWorkspace: (id: string) => request<WorkspaceDetail>(`/workspaces/${id}`),
  /** A few scalars an open page polls to notice a sync or new records (useWorkspace). */
  pulse: (id: string) => request<WorkspacePulse>(`/workspaces/${id}/pulse`),
  /** Opened in a new tab (not fetched): the backend redirects to that email in the
   *  inbox the workspace reads, Gmail or Outlook. */
  emailUrl: (workspaceId: string, threadId: string) =>
    `${API_URL}/api/v1/workspaces/${encodeURIComponent(workspaceId)}/email?thread=${encodeURIComponent(threadId)}`,
  renameWorkspace: (id: string, name: string) =>
    request<WorkspaceSummary>(`/workspaces/${id}`, {
      method: "PATCH",
      body: JSON.stringify({ name }),
    }),
  deleteWorkspace: (id: string) =>
    request<void>(`/workspaces/${id}`, { method: "DELETE" }),
  getApp: (id: string) => request<AppDoc>(`/workspaces/${id}/app`),
  getData: (id: string) => request<DataDoc>(`/workspaces/${id}/data`),
  getGuide: (id: string) => request<GuideDoc>(`/workspaces/${id}/guide`),
  listChanges: (id: string, limit = 100) =>
    request<ChangeRead[]>(`/workspaces/${id}/changes?limit=${limit}`),
  listRuns: (id: string, limit = 30) =>
    request<RunRead[]>(`/workspaces/${id}/runs?limit=${limit}`),
  sendMessage: (id: string, text: string) =>
    post<{ run_id: string }>(`/workspaces/${id}/messages`, { text }),
  syncNow: (id: string) => post<{ run_id: string }>(`/workspaces/${id}/sync`),
  undo: (id: string) => post<DataDoc>(`/workspaces/${id}/undo`),
  rebuild: (id: string) => post<WorkspaceSummary>(`/workspaces/${id}/rebuild`),
  updateSetup: (id: string, body: SetupUpdate) =>
    post<ActiveRun>(`/workspaces/${id}/setup`, body),
};

const shells = new Map<AppRuntime, Promise<AppShell>>();

/**
 * The iframe shell of an app runtime, fetched once per page load and shared by every
 * workspace (v2 inlines the component kit, about 1 MB). A failed fetch is forgotten, so
 * the next call tries again.
 */
export function loadAppShell(runtime: AppRuntime): Promise<AppShell> {
  let shell = shells.get(runtime);
  if (!shell) {
    shell = api.appShell(runtime);
    shells.set(runtime, shell);
    shell.catch(() => shells.delete(runtime));
  }
  return shell;
}

/** Staff-only endpoints (/admin pages). Non-admins get 404 from every one of them. */
export const adminApi = {
  overview: (days: AdminRange) =>
    request<AdminOverview>(`/admin/overview?days=${days}`),
  users: () => request<AdminUserRow[]>("/admin/users"),
  user: (id: string) => request<AdminUserDetail>(`/admin/users/${id}`),
  /** Let the user create `extra` more workspaces this month (support). */
  giveAllowance: (id: string, extra: number) =>
    post<AdminAllowance>(`/admin/users/${id}/allowance`, { extra }),
  workspace: (id: string, days: AdminRange) =>
    request<AdminWorkspaceDetail>(`/admin/workspaces/${id}?days=${days}`),
  run: (id: string) => request<AdminRunDetail>(`/admin/runs/${id}`),
  demo: () => request<DemoInboxState>("/admin/demo"),
  createSeed: (prompt: string, thread_count: number) =>
    post<DemoSeedRead>("/admin/demo/seeds", { prompt, thread_count }),
  cleanupDemo: () => post<{ removed: number }>("/admin/demo/cleanup"),
  access: () => request<AdminAccessState>("/admin/access"),
  grantAccess: (body: AdminGrantCreate) =>
    post<AdminGrant>("/admin/access/grants", body),
  revokeAccess: (id: string) =>
    post<AdminGrant>(`/admin/access/grants/${id}/revoke`),
  syncStripe: () => post<{ synced: number }>("/admin/access/stripe-sync"),
  evals: () => request<EvalsState>("/admin/evals"),
  evalRun: (id: string) => request<EvalRunDetail>(`/admin/evals/${id}`),
  createEval: (repeats: number, scenario_ids: string[]) =>
    post<EvalRunRow>("/admin/evals", { repeats, scenario_ids }),
  cancelEval: (id: string) => post<EvalRunRow>(`/admin/evals/${id}/cancel`),
};

/** The app answers 402 to a signed-in user without a subscription, trial or free access. */
export function isNoAccess(e: unknown): boolean {
  return e instanceof ApiError && e.status === 402;
}

/** Send the user to sign in when the session is missing or expired. */
export function handleAuthError(e: unknown): boolean {
  if (e instanceof ApiError && e.status === 401) {
    window.location.href = "/login";
    return true;
  }
  return false;
}

export function timeAgo(iso: string | null | undefined): string {
  if (!iso) return "not yet";
  const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return `${Math.floor(s / 86400)} d ago`;
}

export function countLabel(counts: Record<string, number>): string {
  const parts = Object.entries(counts)
    .filter(([t]) => !t.startsWith("_"))
    .map(([t, n]) => {
      const noun = t.replace(/_/g, " ");
      return `${n} ${n === 1 || noun.endsWith("s") ? noun : `${noun}s`}`;
    });
  return parts.length ? parts.join(" · ") : "No records yet";
}
