"use client";

/**
 * Sandboxed iframe that runs a workspace's generated app.
 *
 * Security model (build spec §7.2):
 * - `sandbox="allow-scripts"` only: opaque origin, no same-origin access, no popups,
 *   no top navigation, no forms.
 * - srcdoc = fixed shell from the backend (CSP meta, base CSS, bridge) + agent HTML.
 * - The palette goes in by message (`demux:palette`, before the data), so changing it
 *   recolours the running app without reloading it or losing its UI state.
 * - Palette and data are sent on every `load` of the frame's document, not once per
 *   app: browsers can reload an iframe on their own (iOS Safari does after memory
 *   pressure or when a tab comes back), and a reloaded app with no data stays blank.
 *   The iframe's own load event also can't be missed, unlike a message sent before
 *   this page started listening. Rendering is idempotent (checked by appcheck).
 * - Every message is checked with `event.source === iframe.contentWindow`.
 * - `demux:chrome` carries the app's top and bottom colours (`#rrggbb` only) for the page
 *   around it (theme.md §8.4c, `useAppChrome`).
 * - openSource opens the backend's email route in a new tab, which redirects to that
 *   email in the inbox the workspace reads (Gmail or Outlook); it accepts only thread ids
 *   shaped like Gmail's (hex) or Outlook's (base64). openLink accepts only https URLs,
 *   after a confirm dialog owned by this (parent) page.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Button } from "@/components/ui/Button";
import { api, THREAD_ID } from "@/lib/api";
import { readChrome, type AppChrome } from "@/lib/useAppChrome";

export function AppFrame({
  workspaceId,
  shellHead,
  html,
  appVersion,
  palette,
  data,
  changed,
  onError,
  onRendered,
  onChrome,
}: {
  /** For "Open email" (`demux.openSource`). */
  workspaceId: string;
  shellHead: string;
  html: string;
  appVersion: number;
  palette: string;
  data: unknown;
  /** Keys ("type/id") of the records that just changed: the app marks them (§10.3). */
  changed?: string[];
  onError: (message: string | null) => void;
  /** The app rendered its data (used to swap frames without a blank, §7.10). */
  onRendered?: () => void;
  /** The app's edge colours changed (theme.md §8.4c). */
  onChrome?: (chrome: AppChrome) => void;
}) {
  const frameRef = useRef<HTMLIFrameElement>(null);
  // The frame's document has loaded; `readyFor` remembers which one.
  const [readyFor, setReadyFor] = useState<string | null>(null);
  const [pendingLink, setPendingLink] = useState<string | null>(null);

  const srcDoc = useMemo(
    () =>
      `<!doctype html><html><head>${shellHead}</head><body>${html}</body></html>`,
    [shellHead, html],
  );

  const postPalette = useCallback(() => {
    frameRef.current?.contentWindow?.postMessage(
      { type: "demux:palette", palette },
      "*",
    );
  }, [palette]);

  const postData = useCallback(() => {
    frameRef.current?.contentWindow?.postMessage(
      { type: "demux:data", data, changed: changed ?? [] },
      "*",
    );
  }, [data, changed]);
  const rendered = useRef(onRendered);
  const chromeRef = useRef(onChrome);
  useEffect(() => {
    rendered.current = onRendered;
    chromeRef.current = onChrome;
  }, [onRendered, onChrome]);

  const docKey = `${appVersion}:${srcDoc.length}`;
  const ready = readyFor === docKey;

  // Palette first, so the first render already has the right colours.
  useEffect(() => {
    if (ready) postPalette();
  }, [ready, postPalette]);

  useEffect(() => {
    if (ready) postData();
  }, [ready, postData]);

  useEffect(() => {
    function onMessage(event: MessageEvent) {
      if (!frameRef.current || event.source !== frameRef.current.contentWindow)
        return;
      const msg = event.data;
      if (!msg || typeof msg.type !== "string") return;
      if (msg.type === "demux:rendered") {
        onError(null);
        rendered.current?.();
      } else if (msg.type === "demux:error")
        onError(String(msg.message ?? "Unknown error").slice(0, 500));
      else if (msg.type === "demux:chrome") {
        const chrome = readChrome(msg);
        if (chrome) chromeRef.current?.(chrome);
      } else if (msg.type === "demux:openSource") {
        const id = String(msg.threadId ?? "");
        if (THREAD_ID.test(id))
          window.open(
            api.emailUrl(workspaceId, id),
            "_blank",
            "noopener,noreferrer",
          );
      } else if (msg.type === "demux:openLink") {
        const url = String(msg.url ?? "");
        try {
          if (new URL(url).protocol === "https:") setPendingLink(url);
        } catch {
          /* ignore invalid URLs */
        }
      }
    }
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, [onError, workspaceId]);

  function onLoad() {
    if (ready) {
      // The same app's document loaded again: send it everything again.
      postPalette();
      postData();
    } else {
      setReadyFor(docKey); // the effects above send palette, then data
    }
  }

  return (
    <div className="relative h-full w-full">
      <iframe
        key={appVersion}
        ref={frameRef}
        title="Workspace app"
        sandbox="allow-scripts"
        srcDoc={srcDoc}
        onLoad={onLoad}
        referrerPolicy="no-referrer"
        className="h-full w-full border-0 bg-surface"
      />
      {pendingLink && (
        <div className="absolute inset-0 grid animate-[dmx-fade_200ms_var(--ease-dmx)_both] place-items-center bg-[rgb(12_26_46/0.18)] p-4 backdrop-blur-[2px]">
          <div
            role="dialog"
            aria-modal="true"
            aria-labelledby="open-link-title"
            className="w-full max-w-md animate-dmx-rise rounded-lg bg-surface p-6 shadow-panel"
          >
            <p id="open-link-title" className="text-base font-semibold">
              Open this link?
            </p>
            <p className="mt-1 text-sm text-ink-2">
              It opens in a new tab, outside Demux.
            </p>
            <p className="mt-4 rounded-sm bg-surface-2 p-3 font-mono text-xs break-all text-ink-2">
              {pendingLink}
            </p>
            <div className="mt-5 flex justify-end gap-2">
              <Button
                variant="quiet"
                onClick={() => setPendingLink(null)}
                autoFocus
              >
                Cancel
              </Button>
              <Button
                size="sm"
                onClick={() => {
                  window.open(pendingLink, "_blank", "noopener,noreferrer");
                  setPendingLink(null);
                }}
              >
                Open link
              </Button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
