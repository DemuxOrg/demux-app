/**
 * The home-screen icon of one workspace's App alone page (theme.md §8.4c): the first
 * letter of its name, white or ink (whichever reads), on the app's top colour. Square and
 * opaque (iOS rounds it; a maskable one keeps the letter inside Android's safe zone).
 * Public, like the manifest that lists it: it reads nothing but its query.
 */
import { ImageResponse } from "next/og";
import type { NextRequest } from "next/server";
import {
  cleanColor,
  cleanName,
  iconLetter,
  ICON_SIZES,
  inkOn,
} from "@/lib/install";

export function GET(request: NextRequest) {
  const q = request.nextUrl.searchParams;
  const asked = Number(q.get("size"));
  const size = ICON_SIZES.find((s) => s === asked) ?? 512;
  const color = cleanColor(q.get("color"));
  const ink = inkOn(color);
  const letter = iconLetter(cleanName(q.get("name"), ""));
  const scale = q.get("maskable") === "1" ? 0.8 : 1;
  return new ImageResponse(
    <div
      style={{
        width: "100%",
        height: "100%",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        background: color,
        color: ink,
        fontSize: Math.round(size * 0.56 * scale),
        letterSpacing: "-0.02em",
      }}
    >
      {letter || (
        <div
          style={{
            width: Math.round(size * 0.2 * scale),
            height: Math.round(size * 0.2 * scale),
            borderRadius: 9999,
            background: ink,
          }}
        />
      )}
    </div>,
    {
      width: size,
      height: size,
      headers: { "cache-control": "public, max-age=86400" },
    },
  );
}
