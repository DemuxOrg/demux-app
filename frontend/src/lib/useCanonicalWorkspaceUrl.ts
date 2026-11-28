"use client";

import { useEffect } from "react";
import { workspacePath } from "@/lib/workspaceUrl";

/**
 * Once the workspace has loaded, swap the address bar's URL for its current one
 * (`/workspaces/<name>-<short_id>` + `suffix`) when it differs: an old UUID link, a link
 * from before a rename, or the provisional name replaced by the build. Uses
 * `history.replaceState`, so the page doesn't reload and Back doesn't return to it.
 */
export function useCanonicalWorkspaceUrl(
  ws: { name: string; short_id: string } | null,
  suffix = "",
) {
  const path = ws ? workspacePath(ws) + suffix : null;
  useEffect(() => {
    if (!path || window.location.pathname === path) return;
    const { search, hash } = window.location;
    window.history.replaceState(window.history.state, "", path + search + hash);
  }, [path]);
}
