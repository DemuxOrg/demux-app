/**
 * Every signed-in page (/workspaces…, /profile) lives inside the app shell: the sidebar
 * and the data it shares with pages (theme.md §7.13). The route group adds no URL segment.
 * The Beta tag (IS_BETA) is read on the server per request and streams into the sidebar.
 */
import { Suspense, type ReactNode } from "react";
import { AppShell } from "@/components/shell/AppShell";
import { BetaTag } from "@/components/shell/BetaTag";

export default function SignedInLayout({ children }: { children: ReactNode }) {
  return (
    <AppShell
      beta={
        <Suspense fallback={null}>
          <BetaTag />
        </Suspense>
      }
    >
      {children}
    </AppShell>
  );
}
