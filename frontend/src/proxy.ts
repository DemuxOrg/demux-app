/**
 * Optimistic route guard: pages under /workspaces, /profile and /admin need a session cookie,
 * otherwise the user goes to /login. This only checks that the cookie exists; the backend
 * validates the session on every API call (a stale cookie gets a 401 and the page sends
 * the user to /login, which this proxy never redirects; /login only sends the user back once
 * the API accepts the session, and signs out one it refuses, so there is no loop).
 *
 * Only full page loads are guarded. Next's in-app requests (link prefetches and client
 * navigations) always pass: the page they render asks the API, which decides. Next stores
 * a prefetch's answer and replays it on the click, so a redirect given to a background
 * request sent a signed-in user to /login, which found the session valid and sent them
 * back to /workspaces: the "Create workspace" loop.
 *
 * It also drops login cookies left from before AUTH_COOKIE_DOMAIN was set. Those are
 * scoped to the app's host only: the browser never sends them to the API, and since
 * better-auth reads the first of two same-named cookies (the older one), they hide the
 * current `.usedemux.com` cookie and the user looks signed out. A Set-Cookie without a
 * Domain removes only the host-only copy, never the shared one.
 */
import { getSessionCookie } from "better-auth/cookies";
import { NextResponse, type NextRequest } from "next/server";

const LOGIN_COOKIES = ["session_token", "session_data", "dont_remember"].flatMap((name) => [
  `__Secure-demux.${name}`,
  `demux.${name}`,
]);

function dropHostOnlyLoginCookies(request: NextRequest, response: NextResponse) {
  if (!process.env.AUTH_COOKIE_DOMAIN) return response; // then host-only is the real one
  for (const name of LOGIN_COOKIES) {
    if (!request.cookies.has(name)) continue;
    response.cookies.set(name, "", {
      maxAge: 0,
      path: "/",
      httpOnly: true,
      sameSite: "lax",
      secure: name.startsWith("__Secure-"), // browsers ignore a __Secure- cookie without it
    });
  }
  return response;
}

/**
 * A request Next's client router makes inside a loaded page (prefetch or navigation). Next
 * hides its own `RSC` headers from the proxy, so this reads the browser's: a page load is
 * `Sec-Fetch-Mode: navigate`, a fetch() anything else. Without the header (old browsers)
 * the request is treated as a page load and guarded as before.
 */
function inAppRequest(request: NextRequest): boolean {
  const mode = request.headers.get("sec-fetch-mode");
  return mode !== null && mode !== "navigate";
}

export function proxy(request: NextRequest) {
  if (
    request.nextUrl.pathname !== "/login" &&
    !inAppRequest(request) &&
    !getSessionCookie(request, { cookiePrefix: "demux" })
  ) {
    return NextResponse.redirect(new URL("/login", request.url));
  }
  return dropHostOnlyLoginCookies(request, NextResponse.next());
}

export const config = {
  matcher: ["/", "/login", "/workspaces/:path*", "/profile", "/admin/:path*"],
};
