/**
 * The web app manifest of one workspace's App alone page (theme.md §8.4c): added to a
 * phone's home screen, it opens that workspace full screen, under its own name and colour.
 * Public on purpose (browsers fetch manifests without cookies): it reads nothing but its
 * query (`ws` URL segment, `name`, `color`), cleaned by `lib/install.ts`.
 */
import { NextResponse, type NextRequest } from "next/server";
import {
  cleanColor,
  cleanName,
  cleanSegment,
  nameFromSegment,
  workspaceManifest,
} from "@/lib/install";

export function GET(request: NextRequest) {
  const q = request.nextUrl.searchParams;
  const segment = cleanSegment(q.get("ws"));
  if (!segment)
    return NextResponse.json(
      { error: { code: "bad_request", message: "Unknown workspace." } },
      { status: 400 },
    );
  const name = cleanName(q.get("name"), nameFromSegment(segment));
  const body = workspaceManifest(segment, name, cleanColor(q.get("color")));
  return new NextResponse(JSON.stringify(body), {
    headers: {
      "content-type": "application/manifest+json",
      "cache-control": "public, max-age=3600",
    },
  });
}
