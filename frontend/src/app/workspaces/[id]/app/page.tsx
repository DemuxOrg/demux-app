/**
 * The app alone (`/workspaces/[id]/app`, theme.md §8.4b), opened from More → Open in new
 * tab. It lives outside the `(app)` route group on purpose: no app shell, no sidebar,
 * no bar, only the workspace's app in the whole window. Its manifest, touch icon and
 * home-screen title are the workspace's own (theme.md §8.4c): from the URL here, then the
 * real name and colour once the page has loaded the workspace (`useInstallLinks`).
 */
import type { Metadata } from "next";
import { Suspense } from "react";
import { Spinner } from "@/components/ui/Spinner";
import {
  cleanSegment,
  DEFAULT_COLOR,
  installIconUrl,
  installManifestUrl,
  nameFromSegment,
} from "@/lib/install";
import { workspaceRef } from "@/lib/workspaceUrl";
import { WorkspaceAppAlone } from "@/components/WorkspaceAppAlone";

export async function generateMetadata({
  params,
}: Pick<PageProps<"/workspaces/[id]/app">, "params">): Promise<Metadata> {
  const { id } = await params;
  let segment: string | null = null;
  try {
    segment = cleanSegment(decodeURIComponent(id));
  } catch {
    /* a malformed URL keeps Demux's own manifest */
  }
  if (!segment) return { title: "Workspace" };
  const name = nameFromSegment(segment);
  return {
    title: "Workspace",
    manifest: installManifestUrl(segment, name, DEFAULT_COLOR),
    appleWebApp: { capable: true, title: name, statusBarStyle: "default" },
    icons: { apple: installIconUrl(name, DEFAULT_COLOR, 180) },
  };
}

async function Alone({
  params,
}: Pick<PageProps<"/workspaces/[id]/app">, "params">) {
  const { id } = await params;
  return <WorkspaceAppAlone id={workspaceRef(id)} />;
}

export default function WorkspaceAppPage(
  props: PageProps<"/workspaces/[id]/app">,
) {
  return (
    <Suspense
      fallback={
        <div className="grid min-h-dvh place-items-center" aria-label="Loading">
          <Spinner size={28} />
        </div>
      }
    >
      <Alone params={props.params} />
    </Suspense>
  );
}
