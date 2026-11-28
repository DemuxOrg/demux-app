"use client";

/**
 * The build card (theme.md §7.10): the whole build in one white card on the sky.
 *
 * - Its top edge is the progress bar: the build's real progress (`buildProgress`), never
 *   backwards, creeping slowly between two updates so it moves continuously.
 * - Inside: the status (the phase as a title, its real facts under it, the note and
 *   Cancel at the bottom) or, when Demux needs an answer, the question moments (§7.15),
 *   one at a time. Status out (200 ms), question in; after the last question the status
 *   comes back.
 * - The card stays put: only its content changes. It is square at least, and its height
 *   eases to the content (the "Other…" field, the cancel confirmation) instead of jumping.
 */
import dynamic from "next/dynamic";
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { LogoMark } from "@/components/brand/Logo";
import type { Moment } from "@/components/build/model";
import { Button } from "@/components/ui/Button";
import { Spinner } from "@/components/ui/Spinner";
import { useReducedMotion } from "@/lib/useReducedMotion";

// Only builds with an open question download it (theme.md §7.15).
const QuestionMoments = dynamic(
  () => import("@/components/workspace/QuestionMoment"),
  { ssr: false },
);

const OUT_MS = 200;
/** The bar's creep (theme.md §9 Build bar): a step every second, 3% of the gap left. */
const TICK_MS = 1000;
const CREEP = 0.03;

export function BuildCard({
  title,
  detail,
  value,
  limit,
  ready,
  note,
  moments,
  onAnswer,
  onCancel,
}: {
  title: string;
  detail: string | null;
  /** The build's real progress (0–1) and how far the bar may creep past it. */
  value: number;
  limit: number;
  /** The workspace is ready: the bar fills to 100% and Cancel goes. */
  ready: boolean;
  /** "That's everything we need from you…" or the timeout notice. */
  note: string | null;
  moments: Moment[];
  onAnswer: (moment: Moment, value: string) => Promise<void>;
  onCancel: () => Promise<void>;
}) {
  const reduced = useReducedMotion();
  const shown = useBuildBar(value, limit, ready, reduced);

  // Status ⇄ questions. A new question fades the status out first; the questions hand
  // back once their last one has faded out (`onIdle`).
  const asking = moments.length > 0;
  const [view, setView] = useState<"status" | "questions">(
    asking ? "questions" : "status",
  );
  const [statusOut, setStatusOut] = useState(false);
  if (asking && view === "status" && !statusOut) setStatusOut(true);
  if (!asking && statusOut) setStatusOut(false); // it closed before it showed
  useEffect(() => {
    if (!statusOut) return;
    const t = setTimeout(
      () => {
        setView("questions");
        setStatusOut(false);
      },
      reduced ? 0 : OUT_MS,
    );
    return () => clearTimeout(t);
  }, [statusOut, reduced]);
  const backToStatus = useCallback(() => setView("status"), []);

  const [confirming, setConfirming] = useState(false);

  // The card's height follows its content (never under square), eased.
  const inner = useRef<HTMLDivElement>(null);
  const [height, setHeight] = useState<number | null>(null);
  useLayoutEffect(() => {
    const el = inner.current;
    if (!el) return;
    const measure = () => setHeight(el.offsetHeight);
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const pct = Math.round(shown * 100);
  return (
    <section
      aria-label="Building your workspace"
      className="relative w-full max-w-[540px] animate-dmx-rise overflow-hidden rounded-2xl bg-surface shadow-float transition-[height] duration-[360ms] ease-dmx-out motion-reduce:transition-none"
      style={height == null ? undefined : { height }}
    >
      {/* The top edge: clipped by the card's radius, so it follows the corners. */}
      <div
        role="progressbar"
        aria-label="Build progress"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={pct}
        className="absolute inset-x-0 top-0 z-10 h-1 bg-track"
      >
        <div
          className="h-full animate-dmx-flow rounded-r-full bg-brand-flow transition-[width] ease-dmx"
          style={{
            width: `${shown * 100}%`,
            transitionDuration: ready ? "600ms" : "900ms",
            transitionTimingFunction: ready ? "var(--ease-dmx-out)" : undefined,
          }}
        />
      </div>

      <div
        ref={inner}
        className="flex aspect-square w-full flex-col px-7 pt-9 pb-7 sm:px-9 sm:pt-10 sm:pb-8"
      >
        {view === "questions" ? (
          <QuestionMoments
            moments={moments}
            onAnswer={onAnswer}
            onIdle={backToStatus}
          />
        ) : (
          <div
            className={`flex flex-1 animate-dmx-rise flex-col transition-opacity duration-200 ease-dmx ${statusOut ? "opacity-0" : ""}`}
          >
            <div
              className="flex flex-1 flex-col items-center justify-center text-center"
              aria-live="polite"
            >
              <LogoMark size={56} className="animate-dmx-breathe" />
              <p
                key={title}
                className="mt-7 animate-dmx-rise text-[22px] leading-[1.25] font-medium tracking-[-0.01em] text-balance text-ink"
              >
                {title}
              </p>
              <p className="mt-2 min-h-[1.45em] text-[15px] leading-[1.45] text-ink-2 tabular">
                {detail}
              </p>
            </div>

            <div className="mt-6 flex min-h-11 items-end gap-3">
              <p
                className="min-w-0 flex-1 pb-3 text-[13px] leading-[1.45] text-pretty text-ink-3"
                aria-live="polite"
              >
                {note}
              </p>
              {!confirming && !ready && (
                <button
                  type="button"
                  onClick={() => setConfirming(true)}
                  className="-mr-3 h-11 shrink-0 rounded-full px-3 text-[13px] font-medium text-ink-3 transition-colors hover:text-danger"
                >
                  Cancel
                </button>
              )}
            </div>
            {confirming && !ready && (
              <CancelConfirm
                onKeep={() => setConfirming(false)}
                onStop={onCancel}
              />
            )}
          </div>
        )}
      </div>
    </section>
  );
}

/**
 * The bar's width, 0–1: the real progress, never backwards, creeping towards `limit`
 * between two updates (not while the tab is hidden or motion is reduced).
 */
function useBuildBar(
  value: number,
  limit: number,
  ready: boolean,
  reduced: boolean,
): number {
  const target = ready ? 1 : value;
  const [shown, setShown] = useState(target);
  if (target > shown) setShown(target);
  useEffect(() => {
    if (ready || reduced) return;
    const t = setInterval(() => {
      if (document.hidden) return;
      setShown((s) => (s < limit ? s + (limit - s) * CREEP : s));
    }, TICK_MS);
    return () => clearInterval(t);
  }, [limit, ready, reduced]);
  return shown;
}

/** "Stop this build?", inline in the card (theme.md §7.10). */
function CancelConfirm({
  onKeep,
  onStop,
}: {
  onKeep: () => void;
  onStop: () => Promise<void>;
}) {
  const [stopping, setStopping] = useState(false);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onKeep();
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onKeep]);

  async function stop() {
    setStopping(true);
    setFailed(false);
    try {
      await onStop();
    } catch {
      setFailed(true);
      setStopping(false);
    }
  }

  return (
    <div
      role="alertdialog"
      aria-labelledby="cancel-build"
      className="mt-2 flex animate-dmx-rise flex-wrap items-center gap-x-3 gap-y-2 rounded-sm bg-danger-bg px-4 py-2.5"
    >
      <p
        id="cancel-build"
        className="min-w-0 flex-1 basis-60 text-sm text-danger"
      >
        {failed
          ? "Couldn't stop the build. Try again."
          : "Stop this build? The workspace is removed and your prompt goes back in the box."}
      </p>
      <div className="ml-auto flex items-center gap-1">
        <Button variant="quiet" size="sm" onClick={onKeep} autoFocus>
          Keep building
        </Button>
        <button
          type="button"
          onClick={stop}
          disabled={stopping}
          className="inline-flex h-11 items-center gap-2 rounded-full px-3 text-sm font-medium text-danger hover:underline disabled:opacity-70"
        >
          {stopping && <Spinner size={16} />}
          Stop build
        </button>
      </div>
    </div>
  );
}
