"use client";

/**
 * The browser around a workspace's app takes the app's colours (theme.md §8.4c).
 *
 * The app reports the colours at its top and bottom edges (bridge message `demux:chrome`).
 * While a page shows the app and passes them here, the browser's `theme-color` (status bar,
 * Android's address bar, a home-screen app's status bar) is the top colour, and the page
 * behind the app (`html[data-app-chrome]` in globals.css) is painted with both instead of
 * the sky, so no blue shows above, below or around it. Passing null, or unmounting, puts
 * Demux's colours back.
 */
import { useEffect } from "react";

export type AppChrome = { top: string; bottom: string };

const HEX = /^#[0-9a-f]{6}$/i;

/** The colours from a `demux:chrome` message, or null when they aren't plain `#rrggbb`. */
export function readChrome(msg: {
  top?: unknown;
  bottom?: unknown;
}): AppChrome | null {
  const { top, bottom } = msg;
  if (typeof top !== "string" || typeof bottom !== "string") return null;
  if (!HEX.test(top) || !HEX.test(bottom)) return null;
  return { top: top.toLowerCase(), bottom: bottom.toLowerCase() };
}

export function useAppChrome(chrome: AppChrome | null) {
  const top = chrome?.top ?? null;
  const bottom = chrome?.bottom ?? null;
  useEffect(() => {
    if (!top || !bottom) return;
    const root = document.documentElement;
    root.setAttribute("data-app-chrome", "");
    root.style.setProperty("--dmx-app-top", top);
    root.style.setProperty("--dmx-app-bottom", bottom);

    const metas = Array.from(
      document.querySelectorAll<HTMLMetaElement>('meta[name="theme-color"]'),
    );
    const before = metas.map((m) => m.content);
    let added: HTMLMetaElement | null = null;
    if (metas.length) {
      for (const m of metas) m.content = top;
    } else {
      added = document.createElement("meta");
      added.name = "theme-color";
      added.content = top;
      document.head.appendChild(added);
    }

    return () => {
      root.removeAttribute("data-app-chrome");
      root.style.removeProperty("--dmx-app-top");
      root.style.removeProperty("--dmx-app-bottom");
      metas.forEach((m, i) => {
        if (m.isConnected) m.content = before[i];
      });
      added?.remove();
    };
  }, [top, bottom]);
}
