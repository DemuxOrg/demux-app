/**
 * A provider choice (theme.md §8.1): white pill, provider mark, nudging arrow. Google and
 * Microsoft go to their own page (OAuth, a full-page navigation); "another provider"
 * (IMAP) stays on the page and opens the sign-in form (`onClick`).
 */
import { ArrowRight } from "lucide-react";
import { ProviderMark } from "@/components/brand/ProviderMark";
import type { MailProvider } from "@/lib/api";
import { connectMailUrl, PROVIDERS } from "@/lib/mail";

const PILL =
  "group inline-flex h-12 w-full items-center justify-center gap-3 rounded-full border border-line bg-surface px-[22px] text-base font-medium text-ink transition-[background-color,transform] duration-150 ease-dmx hover:bg-surface-2 focus-visible:ring-[3px] focus-visible:ring-violet/25 active:scale-[0.98]";

export function ProviderButton({
  provider,
  onClick,
}: {
  provider: MailProvider;
  onClick?: () => void;
}) {
  const inner = (
    <>
      <ProviderMark provider={provider} />
      Continue with {PROVIDERS[provider].company}
      <ArrowRight
        size={18}
        strokeWidth={2.2}
        aria-hidden
        className="dmx-nudge"
      />
    </>
  );
  if (provider === "imap")
    return (
      <button type="button" onClick={onClick} className={PILL}>
        {inner}
      </button>
    );
  return (
    <a href={connectMailUrl(provider, { next: "new" })} className={PILL}>
      {inner}
    </a>
  );
}
