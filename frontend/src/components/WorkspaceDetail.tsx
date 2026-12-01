"use client";

/**
 * Workspace view (`/workspaces/<name>-<short_id>`, theme.md §8.3–8.4). `id` is the
 * short id (or an old link's UUID); the API takes either.
 *
 * Lives in the app shell: the sidebar holds navigation and the account (no back button,
 * no avatar here).
 *
 * - Building: the live build (§7.10): the top bar and one build card on the sky, its top
 *   edge filling with the build's progress, its text following the build (real facts,
 *   Cancel); question moments (§7.15) inside the card when Demux needs an answer, one at
 *   a time. The app frame boots hidden underneath, records paced into it one by one.
 *   When the build ends, the bar fills, then the card fades out as the app fades in.
 * - Failed: the reason and "Try again".
 * - Ready: the generated app full bleed, edge to edge beside the sidebar (which starts
 *   closed here), so its own look never sits inside Demux's sky. Demux's controls float
 *   over its top-right corner (§7.11 floating bar): sync status or the run chip, and ⋯
 *   (Rename, Open in new tab, Delete). No Undo and no chat in the MVP, no sync button.
 *   On a phone the browser's bars and the page behind the app take the app's own
 *   colours instead of the sky (§8.4c, `useAppChrome`).
 * - Building and ready share one app frame: the frame is never reloaded when the build
 *   ends (only a new app swaps it, without a blank).
 *
 * Loading and polling live in `useWorkspace` (shared with the app-alone page). If
 * loading takes long, the spinner offers a reload.
 */
import { ChevronLeft, X } from "lucide-react";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState, type ReactNode } from "react";
import { LogoMark } from "@/components/brand/Logo";
import {
  buildProgress,
  buildStatus,
  pendingMoments,
  userPartDone,
  type Moment,
} from "@/components/build/model";
import {
  rememberWorkspace,
  useFullBleed,
  useShell,
} from "@/components/shell/AppShell";
import { StatusChip, SyncStatus } from "@/components/StatusChip";
import { Button, ButtonLink } from "@/components/ui/Button";
import { Spinner } from "@/components/ui/Spinner";
import { BuildCard } from "@/components/workspace/BuildCard";
import { LiveFrame } from "@/components/workspace/LiveFrame";
import { MoreMenu } from "@/components/workspace/MoreMenu";
import { api, ApiError, handleAuthError } from "@/lib/api";
import { connectMailUrl, PROVIDERS, readable, useMailReturn } from "@/lib/mail";
import { saveDraftPrompt } from "@/lib/draft";
import { useAppChrome, type AppChrome } from "@/lib/useAppChrome";
import { useRecordDrip, type Data } from "@/lib/useRecordDrip";
import { useReducedMotion } from "@/lib/useReducedMotion";
import { useWorkspace } from "@/lib/useWorkspace";
import { useCanonicalWorkspaceUrl } from "@/lib/useCanonicalWorkspaceUrl";
import { workspacePath } from "@/lib/workspaceUrl";

const TIMEOUT_NOTE = "We went ahead with the recommended answers.";
const DONE_NOTE =
  "That's everything we need from you. You can close this page; your workspace will be ready here.";
const READY_TITLE = "Your workspace is ready";
/** The end of a build (theme.md §7.10): the bar fills, then the card and the app swap. */
const FILL_MS = 700;
const FADE_MS = 300;

export function WorkspaceDetail({ id }: { id: string }) {
  const router = useRouter();
  const { workspaces, reload: reloadList } = useShell();
  const { ws, app, data, shell, error, refresh } = useWorkspace(id);
  const [actionError, setActionError] = useState<string | null>(null); // until next action
  const [appError, setAppError] = useState<string | null>(null);
  const [renaming, setRenaming] = useState(false);
  const [name, setName] = useState("");
  const [busyAction, setBusyAction] = useState<string | null>(null);

  const wsId = ws?.id;
  useEffect(() => {
    if (wsId) rememberWorkspace(wsId);
  }, [wsId]);
  useCanonicalWorkspaceUrl(ws);

  // Keep the drawer's row (name, status dot) in step with this page.
  const status = ws?.status;
  const wsName = ws?.name;
  useEffect(() => {
    if (status) void reloadList();
  }, [status, wsName, reloadList]);

  const active = !!ws?.active_run;
  // The inbox it reads, the user's Gmail or Outlook: a banner while it can't be read
  // (not connected, or needs reconnecting), and the provider's answer after a reconnect
  // (theme.md §8.4).
  const provider = ws?.mail_provider ?? null;
  const mailbox = ws?.mailbox ?? null;
  const unreadable =
    provider !== null && (mailbox === null || !readable(mailbox));
  const mailReturn = useMailReturn();
  const [mailErrorSeen, setMailErrorSeen] = useState(false);
  const mailError = mailErrorSeen
    ? null
    : mailReturn.code === "wrong_account" && mailbox
      ? `Your workspaces read ${mailbox.email}. Sign in with that account to reconnect it.`
      : mailReturn.error;
  const hasBanner =
    unreadable || !!mailError || !!actionError || !!(error && ws);
  const buildRun = ws?.active_run?.kind === "build" ? ws.active_run : null;
  const building = ws?.status === "building" || !!buildRun;
  const failed = ws?.status === "failed" && !building;

  // A build that ends here as ready: "fill" (the bar to 100%), then "fade" (the card out,
  // the app in). A reload on a ready workspace, or a failed build, skips it.
  const reduced = useReducedMotion();
  const [wasBuilding, setWasBuilding] = useState(building);
  const [exit, setExit] = useState<null | "fill" | "fade">(null);
  if (building !== wasBuilding) {
    setWasBuilding(building);
    setExit(!building && !failed && !reduced ? "fill" : null);
  }
  useEffect(() => {
    if (!exit) return;
    const t = setTimeout(
      () => setExit(exit === "fill" ? "fade" : null),
      exit === "fill" ? FILL_MS : FADE_MS,
    );
    return () => clearTimeout(t);
  }, [exit]);

  // The app (or its loading state) takes the whole page: start with the sidebar closed.
  useFullBleed(ws ? !building && !failed && exit !== "fill" : !error);
  // Once the app is in front (the build card fading out or gone), the browser around it
  // takes its colours (§8.4c).
  const [chrome, setChrome] = useState<AppChrome | null>(null);
  useAppChrome(ws && !building && !failed && exit !== "fill" ? chrome : null);

  const onAppError = useCallback((m: string | null) => setAppError(m), []);

  // Question moments (§7.15): `sent` hides an answered moment before the next poll.
  const [sent, setSent] = useState<ReadonlySet<string>>(new Set());
  const setup = buildRun?.setup;
  const moments = building ? pendingMoments(setup, sent) : [];
  const answerMoment = useCallback(
    async (m: Moment, value: string) => {
      setSent((s) => new Set(s).add(m.key));
      try {
        await api.updateSetup(
          id,
          m.kind === "look" ? { look: value } : { answers: { [m.id]: value } },
        );
      } catch (e) {
        if (handleAuthError(e)) return;
        // 409: the build stopped waiting for it meanwhile; anything else: ask again.
        if (!(e instanceof ApiError && e.status === 409))
          setSent((s) => {
            const next = new Set(s);
            next.delete(m.key);
            return next;
          });
      }
      void refresh();
    },
    [id, refresh],
  );

  // "We went ahead with the recommended answers." for 4 s after a moment timed out.
  const timedOut =
    setup?.questions_state === "timed_out" || setup?.look_state === "timed_out";
  const [timedOutSeen, setTimedOutSeen] = useState(timedOut);
  const [note, setNote] = useState<string | null>(null);
  if (timedOut !== timedOutSeen) {
    setTimedOutSeen(timedOut);
    if (timedOut) setNote(TIMEOUT_NOTE);
  }
  useEffect(() => {
    if (note !== TIMEOUT_NOTE) return;
    const t = setTimeout(() => setNote(null), 4000);
    return () => clearTimeout(t);
  }, [note]);

  // Records arrive one by one (§7.10), paused while a moment is open.
  const drip = useRecordDrip(
    (data?.data as Data | undefined) ?? null,
    moments.length > 0,
  );

  async function act(
    key: string,
    fn: () => Promise<unknown>,
  ): Promise<boolean> {
    setActionError(null);
    setBusyAction(key);
    try {
      await fn();
      await refresh();
      return true;
    } catch (e) {
      if (handleAuthError(e)) return false;
      setActionError(
        e instanceof ApiError ? e.message : "Something went wrong. Try again.",
      );
      await refresh();
      return false;
    } finally {
      setBusyAction(null);
    }
  }

  async function sendMessage(text: string) {
    if (!(await act("message", () => api.sendMessage(id, text)))) {
      throw new Error("not sent"); // keeps the text in the box
    }
  }

  function startRename() {
    if (!ws) return;
    setName(ws.name);
    setRenaming(true);
  }

  /** Cancel a build (theme.md §7.10): the workspace goes, its prompt goes back to Create.
   *  The worker notices the deleted run within 2 s and stops it. */
  async function cancelBuild() {
    if (!ws) return;
    try {
      await api.deleteWorkspace(id);
    } catch (e) {
      if (handleAuthError(e)) return;
      if (!(e instanceof ApiError && e.status === 404)) throw e;
    }
    saveDraftPrompt(ws.prompt);
    router.push("/workspaces/new");
    void reloadList(); // frees the slot in the sidebar and on Create
  }

  async function remove() {
    if (
      !window.confirm(
        "Delete this workspace and everything in it? This can't be undone.",
      )
    )
      return;
    try {
      await api.deleteWorkspace(id);
      const others = workspaces?.some((w) => w.id !== ws?.id);
      await reloadList(); // the list no longer shows it
      router.push(others ? "/workspaces" : "/workspaces/new");
    } catch (e) {
      setActionError(
        e instanceof ApiError ? e.message : "Couldn't delete this workspace.",
      );
    }
  }

  if (error && !ws)
    return (
      <div className="flex min-h-dvh flex-col items-center justify-center gap-4 px-4 text-center">
        <p className="text-lg font-medium">{error}</p>
        <ButtonLink href="/workspaces" variant="secondary">
          <ChevronLeft size={16} aria-hidden /> All workspaces
        </ButtonLink>
      </div>
    );
  if (!ws)
    return (
      <div className="grid min-h-dvh place-items-center" aria-label="Loading">
        <SlowLoad size={28} />
      </div>
    );

  const view = building ? "building" : failed ? "failed" : "ready";

  const renameForm = (
    <form
      className="min-w-0 flex-1"
      onSubmit={(e) => {
        e.preventDefault();
        setRenaming(false);
        if (name.trim() && name.trim() !== ws.name)
          act("rename", () => api.renameWorkspace(id, name.trim()));
      }}
    >
      <label htmlFor="ws-name" className="sr-only">
        Workspace name
      </label>
      <input
        id="ws-name"
        autoFocus
        value={name}
        maxLength={200}
        onChange={(e) => setName(e.target.value)}
        onBlur={(e) => e.currentTarget.form?.requestSubmit()}
        onKeyDown={(e) => e.key === "Escape" && setRenaming(false)}
        className="h-11 w-full max-w-md rounded-full bg-white/80 px-4 text-lg font-semibold tracking-[-0.015em] text-ink caret-violet outline-none focus:shadow-[0_0_0_3px_rgb(106_61_240/0.22)]"
      />
    </form>
  );

  const banners = (
    <>
      {unreadable && provider && ws && (
        <div className="glass flex flex-wrap items-center gap-3 rounded-lg px-5 py-3 shadow-glass">
          <p className="min-w-0 flex-1 text-sm">
            {mailbox
              ? `${PROVIDERS[provider].label} needs reconnecting. Reconnect to keep this workspace updated.`
              : `${PROVIDERS[provider].label} isn't connected. Connect it to keep this workspace updated.`}
          </p>
          <ButtonLink
            href={connectMailUrl(provider, {
              next: "workspace",
              workspace: ws.id,
            })}
            external
            size="sm"
          >
            {mailbox ? "Reconnect" : "Connect"} {PROVIDERS[provider].label}
          </ButtonLink>
        </div>
      )}
      {mailError && (
        <div
          role="alert"
          className="flex items-center gap-3 rounded-lg bg-danger-bg py-1 pr-1 pl-5 text-sm text-danger shadow-input"
        >
          <p className="min-w-0 flex-1 py-2">{mailError}</p>
          <DismissButton onClick={() => setMailErrorSeen(true)} />
        </div>
      )}
      {(actionError || (error && ws)) && (
        <div
          role="alert"
          className="flex items-center gap-3 rounded-lg bg-danger-bg py-1 pr-1 pl-5 text-sm text-danger shadow-input"
        >
          <p className="min-w-0 flex-1 py-2">{actionError || error}</p>
          {actionError && (
            <DismissButton onClick={() => setActionError(null)} />
          )}
        </div>
      )}
    </>
  );

  if (view === "failed")
    return (
      <div className="flex h-dvh flex-col">
        <TopBar name={ws.name} status={ws.status} kind={ws.active_run?.kind} />
        {hasBanner && (
          <div className="flex flex-col gap-3 px-4 pb-3 sm:px-6 lg:px-8">
            {banners}
          </div>
        )}
        <main className="relative min-h-0 flex-1">
          <div className="flex h-full justify-center overflow-y-auto px-4 pt-[clamp(8px,6vh,72px)] pb-16">
            <section className="h-fit w-full max-w-[620px] animate-dmx-rise rounded-2xl bg-surface px-7 pt-9 pb-7 shadow-float sm:px-9">
              <LogoMark size={46} />
              <h2 className="mt-6 text-[30px] leading-[1.1] font-medium tracking-[-0.03em]">
                We couldn&apos;t build this workspace
              </h2>
              <p className="mt-3 text-base text-ink-2">
                {ws.last_error?.replace(/^[A-Za-z_]+: /, "") ||
                  "The build stopped before it finished."}
              </p>
              <p className="mt-4 rounded-sm bg-surface-2 px-4 py-3 text-sm text-ink-2">
                “{ws.prompt}”
              </p>
              <div className="mt-6 flex flex-wrap items-center justify-between gap-3">
                <button
                  type="button"
                  onClick={remove}
                  className="rounded text-sm font-medium text-ink-2 hover:text-danger hover:underline"
                >
                  Delete workspace
                </button>
                <Button
                  loading={busyAction === "rebuild"}
                  onClick={() => act("rebuild", () => api.rebuild(id))}
                >
                  Try again
                </Button>
              </div>
            </section>
          </div>
        </main>
      </div>
    );

  const events = buildRun?.events ?? [];
  const phase = exit
    ? { title: READY_TITLE, detail: null }
    : buildStatus(events, ws.record_counts);
  const progress = buildProgress(events);
  const cardNote = exit
    ? null
    : (note ?? (building && userPartDone(setup) ? DONE_NOTE : null));
  // The build card covers the page until the workspace is ready (and through its exit).
  const covered = building || exit !== null;

  // Building and ready: one tree, so the app frame survives the end of the build.
  return (
    <div className="relative h-dvh">
      <main className="absolute inset-0">
        <section
          aria-label="Workspace app"
          inert={covered}
          className={`relative h-full overflow-hidden transition-opacity duration-300 ease-dmx motion-reduce:transition-none ${
            covered && exit !== "fade" ? "opacity-0" : ""
          }`}
        >
          {app && shell && drip.data ? (
            <LiveFrame
              workspaceId={ws.id}
              app={app}
              shellHead={shell.head}
              data={drip.data}
              changed={drip.changed}
              palette={ws.palette}
              onError={onAppError}
              onChrome={setChrome}
            />
          ) : (
            <div
              className="grid h-full place-items-center"
              aria-label="Loading the app"
            >
              <SlowLoad size={24} />
            </div>
          )}
        </section>

        {!covered && (
          <>
            {/* Floating bar (§7.11): over the app's top-right corner, as small as it can be. */}
            <div
              className={`glass absolute top-3 right-3 z-10 flex max-w-[calc(100%-96px)] animate-dmx-rise items-center gap-1 rounded-full shadow-glass ${renaming || ws.active_run ? "p-1" : ""}`}
            >
              {renaming ? (
                <div className="flex w-[260px] max-w-full">{renameForm}</div>
              ) : (
                <>
                  {ws.active_run && (
                    <span className="inline-flex min-w-0 pl-2">
                      <StatusChip
                        status={ws.status}
                        activeKind={ws.active_run.kind}
                      />
                    </span>
                  )}
                  <MoreMenu
                    onRename={startRename}
                    onDelete={remove}
                    newTabHref={`${workspacePath(ws)}/app`}
                    header={<SyncStatus lastSyncedAt={ws.last_synced_at} />}
                  />
                </>
              )}
            </div>

            <FloatingBanners>
              {banners}
              {appError && (
                <div
                  role="alert"
                  className="flex animate-dmx-rise flex-wrap items-center gap-3 rounded-md bg-danger-bg py-1.5 pr-1.5 pl-4 text-sm text-danger shadow-input"
                >
                  <span className="min-w-0 flex-1">
                    This workspace hit a display error.
                  </span>
                  <Button
                    size="sm"
                    disabled={active}
                    onClick={() =>
                      sendMessage(
                        `The app shows this error, please fix the app: ${appError}`,
                      ).catch(() => undefined)
                    }
                  >
                    Fix it
                  </Button>
                  <DismissButton onClick={() => setAppError(null)} />
                </div>
              )}
            </FloatingBanners>
          </>
        )}
      </main>

      {covered && (
        // The live build (§7.10): top bar, banners, and the build card on the sky.
        <div
          className={`absolute inset-0 flex flex-col transition-opacity duration-300 ease-dmx motion-reduce:transition-none ${
            exit === "fade" ? "pointer-events-none opacity-0" : ""
          }`}
        >
          <TopBar
            name={ws.name}
            status={ws.status}
            kind={ws.active_run?.kind}
          />
          {building && hasBanner && (
            <div className="flex flex-col gap-3 px-4 pb-3 sm:px-6 lg:px-8">
              {banners}
            </div>
          )}
          <div className="flex min-h-0 flex-1 overflow-y-auto px-4 pt-2 pb-[clamp(16px,8vh,96px)] sm:px-6">
            {/* `m-auto`: centred, and scrolls instead of clipping on a short screen. */}
            <div className="m-auto flex w-full justify-center">
              <BuildCard
                title={phase.title}
                detail={phase.detail}
                value={progress.value}
                limit={progress.limit}
                ready={exit !== null}
                note={cardNote}
                moments={moments}
                onAnswer={answerMoment}
                onCancel={cancelBuild}
              />
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

/** The top bar while building or failed (§7.11): name and status, on the sky. */
function TopBar({
  name,
  status,
  kind,
}: {
  name: string;
  status: React.ComponentProps<typeof StatusChip>["status"];
  kind: React.ComponentProps<typeof StatusChip>["activeKind"];
}) {
  return (
    <header className="flex flex-wrap items-center gap-x-3 gap-y-2 py-[18px] pr-4 pl-[var(--dmx-gutter)] transition-[padding] duration-[360ms] ease-dmx-out sm:pr-6 lg:pr-8">
      <div className="flex min-h-11 min-w-0 flex-1 items-center gap-1 max-sm:basis-full">
        <h1 className="truncate pl-1 text-lg leading-[1.3] font-semibold tracking-[-0.015em]">
          {name}
        </h1>
        <span className="ml-1">
          <StatusChip status={status} activeKind={kind} />
        </span>
      </div>
    </header>
  );
}

/** Banners over a full-bleed app: under the floating bar, centered (§7.11). */
export function FloatingBanners({ children }: { children: ReactNode }) {
  return (
    <div className="pointer-events-none absolute inset-x-3 top-[72px] z-10 mx-auto flex max-w-[560px] flex-col gap-2 *:pointer-events-auto">
      {children}
    </div>
  );
}

function DismissButton({ onClick }: { onClick: () => void }) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-label="Dismiss"
      className="grid size-11 place-items-center rounded-full hover:bg-white/60"
    >
      <X size={16} aria-hidden />
    </button>
  );
}

/** A spinner that, if loading takes longer than it should, offers to reload the page. */
function SlowLoad({ size }: { size: number }) {
  const [slow, setSlow] = useState(false);
  useEffect(() => {
    const timer = setTimeout(() => setSlow(true), 15000);
    return () => clearTimeout(timer);
  }, []);
  return (
    <div className="flex flex-col items-center gap-4 px-4 text-center">
      <Spinner size={size} />
      {slow && (
        <div className="flex animate-dmx-rise flex-col items-center gap-3">
          <p className="text-sm text-ink-2">
            This is taking longer than usual.
          </p>
          <Button
            variant="secondary"
            size="sm"
            onClick={() => window.location.reload()}
          >
            Reload
          </Button>
        </div>
      )}
    </div>
  );
}
