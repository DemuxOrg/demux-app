/** `/workspaces/new`: connect the inbox this workspace reads (Gmail or Outlook), then "Hello, name" and the prompt. */
import type { Metadata } from "next";
import { CreateWorkspace } from "@/components/home/CreateWorkspace";
import { PageTransition } from "@/components/motion/PageTransition";

export const metadata: Metadata = { title: "Create workspace" };

export default function NewWorkspacePage() {
  return (
    <PageTransition>
      <CreateWorkspace />
    </PageTransition>
  );
}
