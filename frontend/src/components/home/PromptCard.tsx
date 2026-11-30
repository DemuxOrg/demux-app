"use client";

/**
 * The signature prompt card (theme.md §7.2) with example chips (§7.3) and Build.
 * `blocked`: the prompt can be typed but not built yet (no inbox picked, §8.2); trying
 * to build calls `onBlocked`.
 *
 * `cacheComponents` keeps this page alive, hidden, after Build opens the new workspace,
 * so its state would still hold the old prompt and the busy Build button when the user
 * comes back to Create. Once a build has started, the card empties itself as the page
 * is hidden (effects are torn down then), so it is fresh the next time it shows.
 */
import { ArrowRight } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import { LogoMark } from "@/components/brand/Logo";
import { Button } from "@/components/ui/Button";
import { clearDraftPrompt, useDraftPrompt } from "@/lib/draft";

const EXAMPLES = ["Unpaid invoices and who I owe", "Job applications by stage"];

export function PromptCard({
  disabled,
  blocked = false,
  onBlocked,
  onBuild,
}: {
  disabled: boolean;
  blocked?: boolean;
  onBlocked?: () => void;
  onBuild: (prompt: string) => Promise<boolean>;
}) {
  const id = useId();
  // What the user typed; until they type, a cancelled build's prompt (theme.md §7.10).
  const [typed, setTyped] = useState<string | null>(null);
  const draft = useDraftPrompt();
  const prompt = typed ?? draft;
  const setPrompt = (value: string) => {
    if (draft) clearDraftPrompt();
    setTyped(value);
  };
  const [busy, setBusy] = useState(false);
  const built = useRef(false);

  useEffect(
    () => () => {
      if (!built.current) return;
      built.current = false;
      setTyped(null);
      setBusy(false);
    },
    [],
  );

  async function submit(e?: React.FormEvent) {
    e?.preventDefault();
    if (!prompt.trim() || disabled || busy) return;
    if (blocked) {
      onBlocked?.();
      return;
    }
    setBusy(true);
    clearDraftPrompt();
    const ok = await onBuild(prompt.trim());
    // On success the page navigates away and stays busy until it is hidden (above).
    if (ok) built.current = true;
    else setBusy(false);
  }

  return (
    <form
      onSubmit={submit}
      className="w-full max-w-[760px] rounded-2xl bg-surface px-6 pt-6 pb-[18px] shadow-float"
    >
      <div className="flex gap-4">
        <LogoMark size={46} className="mt-0.5 hidden sm:block" />
        <label htmlFor={id} className="sr-only">
          Describe what you want to keep track of
        </label>
        <textarea
          id={id}
          value={prompt}
          onChange={(e) => setPrompt(e.target.value)}
          onKeyDown={(e) => {
            // Enter builds; Shift+Enter adds a new line. Not while an IME is composing.
            if (e.key !== "Enter" || e.shiftKey || e.nativeEvent.isComposing)
              return;
            e.preventDefault();
            void submit();
          }}
          rows={3}
          maxLength={4000}
          disabled={disabled}
          placeholder="Describe what you want to keep track of…"
          className="min-h-[96px] w-full resize-none border-0 bg-transparent text-[22px] leading-[1.4] tracking-[-0.01em] text-ink caret-violet outline-none placeholder:text-ink-3 focus:shadow-none focus-visible:shadow-none disabled:opacity-60"
        />
      </div>
      <div className="mt-4 flex flex-wrap items-end gap-3">
        <div className="flex min-w-0 flex-1 basis-full flex-wrap gap-2 sm:basis-0">
          {EXAMPLES.map((ex) => (
            <button
              type="button"
              key={ex}
              disabled={disabled}
              onClick={() => setPrompt(ex)}
              className="h-9 rounded-full border border-chip-line whitespace-nowrap bg-surface-3 px-3.5 text-sm font-medium text-ink-2 transition-[background-color,border-color,color,transform] duration-200 ease-dmx hover:-translate-y-px hover:border-[#DCD2FD] hover:bg-violet-soft hover:text-violet-ink active:translate-y-0 active:scale-[0.97] disabled:pointer-events-none disabled:opacity-40"
            >
              {ex}
            </button>
          ))}
        </div>
        <Button
          type="submit"
          loading={busy}
          disabled={disabled || blocked || !prompt.trim()}
          className="ml-auto"
        >
          Build{" "}
          <ArrowRight
            size={18}
            strokeWidth={2.2}
            aria-hidden
            className="dmx-nudge"
          />
        </Button>
      </div>
    </form>
  );
}
