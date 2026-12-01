/**
 * Home-screen install of a workspace's App alone page (theme.md §8.4c): the URLs of its
 * manifest (`/install/manifest`) and icon (`/install/icon`), and the cleaning both routes
 * apply to what they are given. The browser fetches both without cookies, so they take
 * everything from the URL; the page puts the workspace's name and colour there.
 */
import { workspaceRef } from "@/lib/workspaceUrl";

export const DEFAULT_COLOR = "#5ea7f4";
export const ICON_SIZES = [180, 192, 512] as const;

const HEX = /^#[0-9a-f]{6}$/i;
const SEGMENT = /^[a-z0-9-]{1,120}$/;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const MAX_NAME = 60;
const INK = "#0c1a2e";

export function cleanColor(value: string | null | undefined): string {
  return value && HEX.test(value) ? value.toLowerCase() : DEFAULT_COLOR;
}

/** A workspace URL segment (`job-applications-k3x9p2ab`, or an old link's UUID), else null. */
export function cleanSegment(value: string | null | undefined): string | null {
  return value && SEGMENT.test(value) ? value : null;
}

/** One line of plain text, at most 60 characters; `fallback` when nothing is left. */
export function cleanName(
  value: string | null | undefined,
  fallback = "Workspace",
): string {
  const name = Array.from(
    (value ?? "")
      .replace(/[\p{Cc}\p{Cf}]/gu, "")
      .replace(/\s+/g, " ")
      .trim(),
  )
    .slice(0, MAX_NAME)
    .join("")
    .trim();
  return name || fallback;
}

/** "job-applications-k3x9p2ab" → "Job applications" (before the page knows the real name). */
export function nameFromSegment(segment: string): string {
  if (UUID.test(segment) || !segment.includes("-")) return "Workspace";
  const words = segment
    .slice(0, segment.lastIndexOf("-"))
    .replace(/-+/g, " ")
    .trim();
  return words ? words[0].toUpperCase() + words.slice(1) : "Workspace";
}

/** The icon's letter: the name's first A–Z or 0–9 (accents dropped), else "". */
export function iconLetter(name: string): string {
  const plain = name.normalize("NFKD").replace(/[̀-ͯ]/g, "");
  return (plain.match(/[A-Za-z0-9]/)?.[0] ?? "").toUpperCase();
}

/** White or ink on `color`, whichever has more contrast. */
export function inkOn(color: string): string {
  const lum = (hex: string) => {
    const [r, g, b] = [1, 3, 5].map((i) => {
      const c = parseInt(hex.slice(i, i + 2), 16) / 255;
      return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
    });
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  const l = lum(cleanColor(color));
  const onWhite = 1.05 / (l + 0.05);
  const onInk = (l + 0.05) / (lum(INK) + 0.05);
  return onWhite >= onInk ? "#ffffff" : INK;
}

export function installIconUrl(
  name: string,
  color: string,
  size: number,
  maskable = false,
): string {
  const q = new URLSearchParams({
    name: cleanName(name),
    color: cleanColor(color),
    size: String(size),
  });
  if (maskable) q.set("maskable", "1");
  return `/install/icon?${q}`;
}

export function installManifestUrl(
  segment: string,
  name: string,
  color: string,
): string {
  const q = new URLSearchParams({
    ws: segment,
    name: cleanName(name),
    color: cleanColor(color),
  });
  return `/install/manifest?${q}`;
}

/** The manifest of one workspace's App alone page. */
export function workspaceManifest(
  segment: string,
  name: string,
  color: string,
) {
  const c = cleanColor(color);
  return {
    // The short id, so a rename doesn't make it another app.
    id: `/workspaces/${workspaceRef(segment)}/app`,
    name,
    // The phone shortens it under the icon, as it does for any app.
    short_name: name,
    start_url: `/workspaces/${segment}/app`,
    scope: "/",
    display: "standalone",
    background_color: c,
    theme_color: c,
    icons: [
      {
        src: installIconUrl(name, c, 192),
        sizes: "192x192",
        type: "image/png",
      },
      {
        src: installIconUrl(name, c, 512),
        sizes: "512x512",
        type: "image/png",
      },
      {
        src: installIconUrl(name, c, 512, true),
        sizes: "512x512",
        type: "image/png",
        purpose: "maskable",
      },
    ],
  };
}
