"use client";

/**
 * Loads one workspace and keeps it fresh: the workspace (status, runs), its data, its
 * app and the fixed iframe shell for the app's runtime. Used by the workspace page and
 * the app-alone page (theme.md §8.4, §8.4b).
 *
 * Polls GET /workspaces/{id} every 2 s while a run is active. Otherwise it polls the
 * workspace's pulse (a few scalars, GET /workspaces/{id}/pulse) every 3 s and reloads
 * only when it moved: a sync the worker started for new mail shows within seconds
 * (theme.md §7.11). A full reload still happens every 60 s, and at once when the page
 * comes back into view (phones pause timers in the background). Refetches data / app
 * only when their versions change. A version counts as loaded only
 * once its fetch succeeded, and a failed shell fetch is retried, so a dropped request
 * never leaves the page spinning. A poll that returns the same workspace keeps the old
 * object, so the page doesn't re-render every 2–20 s for nothing.
 */
import {
  startTransition,
  useCallback,
  useEffect,
  useRef,
  useState,
} from "react";
import {
  api,
  ApiError,
  handleAuthError,
  loadAppShell,
  type AppDoc,
  type AppRuntime,
  type AppShell,
  type DataDoc,
  type WorkspaceDetail,
} from "@/lib/api";

const ACTIVE_MS = 2000; // full reloads while a run is active
const PULSE_MS = 3000; // pulse checks otherwise
const FULL_MS = 60000; // a full reload at least this often (a rename in another tab…)

/** Same content (polls return fresh objects even when nothing changed). */
export function same<T>(a: T | null, b: T): boolean {
  return a !== null && JSON.stringify(a) === JSON.stringify(b);
}

export const NOT_FOUND = "This workspace doesn't exist, or it was deleted.";

export function useWorkspace(id: string) {
  const [ws, setWs] = useState<WorkspaceDetail | null>(null);
  // The fixed iframe shell per app runtime (v2 inlines the component kit).
  const [shells, setShells] = useState<Partial<Record<AppRuntime, AppShell>>>(
    {},
  );
  const [app, setApp] = useState<AppDoc | null>(null);
  const [data, setData] = useState<DataDoc | null>(null);
  const [error, setError] = useState<string | null>(null);
  const seen = useRef({ data: -1, app: -1 });
  const latest = useRef<WorkspaceDetail | null>(null);
  const lastFull = useRef(0);
  const checking = useRef(false);

  const refresh = useCallback(async () => {
    try {
      const w = await api.getWorkspace(id);
      // An older answer from an overlapping refresh: the newer one already applied.
      if (latest.current && w.data_version < latest.current.data_version) return;
      latest.current = w;
      lastFull.current = Date.now();
      // Polls mostly return what we have: keep the same object so nothing re-renders.
      startTransition(() => setWs((prev) => (same(prev, w) ? prev : w)));
      const jobs: Promise<unknown>[] = [];
      if (w.data_version !== seen.current.data) {
        const version = w.data_version;
        jobs.push(
          api.getData(id).then((d) => {
            // Two refreshes can overlap (the poll and the page coming back into view):
            // an older answer arriving last must not replace newer data.
            if (version < seen.current.data) return;
            setData(d);
            seen.current.data = version;
          }),
        );
      }
      if (w.app_version !== seen.current.app) {
        const version = w.app_version;
        jobs.push(
          api.getApp(id).then((a) => {
            if (version < seen.current.app) return; // an older answer, arriving last
            setApp(a);
            seen.current.app = version;
          }),
        );
      }
      await Promise.all(jobs);
      setError(null);
    } catch (e) {
      if (handleAuthError(e)) return;
      if (e instanceof ApiError && e.status === 404) {
        setError(NOT_FOUND);
        return;
      }
      setError(
        e instanceof Error ? e.message : "Couldn't load this workspace.",
      );
    }
  }, [id]);

  /** Reloads only when the pulse moved (or the last full reload is old). Data and app
   *  versions are compared with what loaded, so a failed fetch is retried. */
  const check = useCallback(async () => {
    if (checking.current) return;
    checking.current = true;
    try {
      if (Date.now() - lastFull.current >= FULL_MS) return await refresh();
      const p = await api.pulse(id);
      const w = latest.current;
      if (
        !w ||
        p.status !== w.status ||
        p.last_synced_at !== w.last_synced_at ||
        p.active_run_id !== (w.active_run?.id ?? null) ||
        p.data_version !== seen.current.data ||
        p.app_version !== seen.current.app
      )
        await refresh();
    } catch {
      await refresh(); // reports the error (or the sign-in redirect) itself
    } finally {
      checking.current = false;
    }
  }, [id, refresh]);

  // Every new app is a studio (v3) app: fetch its shell now, alongside the workspace,
  // instead of after the app arrives (a waterfall of three requests). Cached per page.
  useEffect(() => {
    void loadAppShell("v3").catch(() => undefined);
  }, []);

  const runtime = app?.runtime;
  const [shellRetry, setShellRetry] = useState(0);
  useEffect(() => {
    if (!runtime || shells[runtime]) return;
    let live = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    loadAppShell(runtime).then(
      (s) => {
        if (live) setShells((x) => ({ ...x, [runtime]: s }));
      },
      () => {
        if (live) timer = setTimeout(() => setShellRetry((n) => n + 1), 3000);
      },
    );
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [runtime, shells, shellRetry]);
  const shell = runtime ? shells[runtime] : undefined;

  const active = !!ws?.active_run;
  useEffect(() => {
    const first = setTimeout(refresh, 0);
    // A hidden tab doesn't poll; the visibility handler below catches up on return.
    const timer = setInterval(
      () => {
        if (!document.hidden) void (active ? refresh() : check());
      },
      active ? ACTIVE_MS : PULSE_MS,
    );
    return () => {
      clearTimeout(first);
      clearInterval(timer);
    };
  }, [refresh, check, active]);

  // Phones pause timers while the tab is in the background: catch up on return.
  useEffect(() => {
    const onShow = () => {
      if (document.visibilityState === "visible") void refresh();
    };
    document.addEventListener("visibilitychange", onShow);
    window.addEventListener("pageshow", onShow);
    return () => {
      document.removeEventListener("visibilitychange", onShow);
      window.removeEventListener("pageshow", onShow);
    };
  }, [refresh]);

  return { ws, app, data, shell, error, refresh };
}
