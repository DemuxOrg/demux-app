"use client";

/**
 * Keeps the App alone page installable as its own app (theme.md §8.4c): once the workspace
 * has loaded, its manifest, Apple touch icon and home-screen title (first rendered from
 * the URL by the page's metadata) carry the real name and the app's top colour. Restored
 * on unmount, so another page never keeps them.
 */
import { useEffect } from "react";
import {
  cleanName,
  DEFAULT_COLOR,
  installIconUrl,
  installManifestUrl,
} from "@/lib/install";
import { workspacePath } from "@/lib/workspaceUrl";

export function useInstallLinks(
  ws: { name: string; short_id: string } | null,
  color: string | null,
) {
  const name = ws ? cleanName(ws.name) : null;
  const segment = ws ? workspacePath(ws).split("/")[2] : null;
  const c = color ?? DEFAULT_COLOR;
  useEffect(() => {
    if (!name || !segment) return;
    const set = [
      ['link[rel="manifest"]', "href", installManifestUrl(segment, name, c)],
      ['link[rel="apple-touch-icon"]', "href", installIconUrl(name, c, 180)],
      ['meta[name="apple-mobile-web-app-title"]', "content", name],
    ] as const;
    const undo: (() => void)[] = [];
    for (const [selector, attr, value] of set) {
      const el = document.head.querySelector(selector);
      if (!el) continue;
      const before = el.getAttribute(attr);
      el.setAttribute(attr, value);
      undo.push(() => {
        if (el.isConnected && before !== null) el.setAttribute(attr, before);
      });
    }
    return () => undo.forEach((f) => f());
  }, [name, segment, c]);
}
