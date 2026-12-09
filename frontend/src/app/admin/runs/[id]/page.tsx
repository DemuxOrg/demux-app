"use client";

/**
 * One run step by step (theme.md §7.14): why it failed, every step the agent logged and
 * every model call it made. Refreshes while the run is queued or running.
 */
import Link from "next/link";
import { use, useEffect } from "react";
import { KIND } from "@/components/admin/RunsTable";
import {
  Card,
  Empty,
  ErrorNote,
  Loading,
  PageHeader,
  Pill,
  StatTile,
  Tiles,
  compact,
  dateTime,
  duration,
  num,
  statusTone,
  useAdminData,
  usd,
} from "@/components/admin/ui";
import { adminApi, type AdminRunDetail } from "@/lib/api";

const ms = (iso: string) => new Date(iso).getTime();

/** Time from `start` to `iso`: "+1.2 s", "+2 min 5 s" (negative while queued). */
function since(start: string, iso: string): string {
  const s = (ms(iso) - ms(start)) / 1000;
  const sign = s < 0 ? "−" : "+";
  const a = Math.abs(s);
  if (a < 10) return `${sign}${a.toFixed(1)} s`;
  if (a < 60) return `${sign}${Math.round(a)} s`;
  return `${sign}${Math.floor(a / 60)} min ${Math.round(a % 60)} s`;
}

type Step = {
  at: string;
  label: string;
  progress?: string;
  where?: string;
  failed?: boolean;
};

function steps(d: AdminRunDetail): Step[] {
  const out: Step[] = [{ at: d.created_at, label: "Queued" }];
  if (d.started_at) out.push({ at: d.started_at, label: "Started" });
  for (const e of d.timeline) {
    out.push({
      at: e.at,
      label: e.label,
      progress:
        e.done != null && e.total != null
          ? `${num(e.done)} of ${num(e.total)} threads`
          : undefined,
      where: [e.phase, e.tool].filter(Boolean).join(" · ") || undefined,
    });
  }
  if (d.finished_at) {
    const failed = d.status === "failed";
    out.push({
      at: d.finished_at,
      label: failed ? "Failed" : "Done",
      where: failed ? (d.error_code ?? undefined) : undefined,
      failed,
    });
  }
  return out;
}

function WhyItFailed({ d }: { d: AdminRunDetail }) {
  const why =
    d.error_detail ??
    (d.error_code === "cannot_build"
      ? "This reason is drawn from the inbox, so it isn't shown here."
      : "No readable reason was recorded.");
  return (
    <section className="rounded-lg bg-danger-bg px-[22px] py-5">
      <h2 className="text-[13px] font-semibold text-danger">Why it failed</h2>
      <p className="mt-1 text-[15px] text-pretty break-words text-ink">{why}</p>
      {d.error_code && (
        <p className="mt-1 text-[13px] text-ink-3">{d.error_code}</p>
      )}
    </section>
  );
}

function Steps({ d }: { d: AdminRunDetail }) {
  const start = d.started_at ?? d.created_at;
  const rows = steps(d);
  return (
    <>
      <ol className="flex flex-col">
        {rows.map((s, i) => (
          <li
            key={i}
            className="flex items-baseline gap-4 border-t border-line-soft py-2.5 first:border-t-0"
          >
            <span className="tabular w-16 shrink-0 text-[13px] text-ink-3">
              {since(start, s.at)}
            </span>
            <span
              className={`min-w-0 flex-1 text-sm break-words ${s.failed ? "font-medium text-danger" : "text-ink"}`}
            >
              {s.label}
              {s.progress && (
                <span className="text-[13px] text-ink-3"> · {s.progress}</span>
              )}
            </span>
            {s.where && (
              <span
                className={`shrink-0 text-right text-xs ${s.failed ? "text-danger" : "text-ink-3"}`}
              >
                {s.where}
              </span>
            )}
          </li>
        ))}
      </ol>
      {!d.timeline.length && d.finished_at && (
        <p className="pt-2 text-[13px] text-ink-3">No steps were logged.</p>
      )}
    </>
  );
}

function Calls({ d }: { d: AdminRunDetail }) {
  if (!d.llm_calls.length) return <Empty>No model calls.</Empty>;
  const start = d.started_at ?? d.created_at;
  return (
    <div className="-mx-[22px] overflow-x-auto px-[22px]">
      <table className="w-full min-w-[860px] text-sm">
        <thead>
          <tr className="text-[13px] text-ink-3">
            {[
              "Time",
              "Phase",
              "Model",
              "Tokens in",
              "Cached",
              "Tokens out",
              "Latency",
              "Cost",
              "Status",
            ].map((h, i) => (
              <th
                key={h}
                scope="col"
                className={`pb-2 font-medium ${i >= 3 && i <= 7 ? "pr-4 text-right" : "pr-4 text-left"}`}
              >
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {d.llm_calls.map((c, i) => (
            <tr key={i} className="h-11 border-t border-line-soft">
              <td className="tabular pr-4 text-ink-3">
                {since(start, c.created_at)}
              </td>
              <td className="pr-4 text-ink-2">{c.phase}</td>
              <td
                className="max-w-[260px] truncate pr-4 text-ink-2"
                title={c.model}
              >
                {c.model}
              </td>
              <td className="tabular pr-4 text-right">{num(c.input_tokens)}</td>
              <td className="tabular pr-4 text-right text-ink-2">
                {num(c.cached_input_tokens)}
              </td>
              <td className="tabular pr-4 text-right">
                {num(c.output_tokens)}
              </td>
              <td className="tabular pr-4 text-right text-ink-2">
                {(c.latency_ms / 1000).toFixed(1)} s
              </td>
              <td className="tabular pr-4 text-right font-medium">
                {usd(c.cost_usd)}
              </td>
              <td>
                <span className="inline-flex items-center gap-2">
                  <Pill tone={c.status === "ok" ? "success" : "danger"}>
                    {c.status}
                  </Pill>
                  {c.error_code && (
                    <span className="text-[13px] text-ink-3">
                      {c.error_code}
                    </span>
                  )}
                </span>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export default function AdminRunPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = use(params);
  const { data, error, notFound, reload } = useAdminData(`run-${id}`, () =>
    adminApi.run(id),
  );
  const active = data?.status === "queued" || data?.status === "running";

  useEffect(() => {
    if (!active) return;
    const t = setInterval(reload, 3000);
    return () => clearInterval(t);
  }, [active, reload]);

  if (notFound)
    return <ErrorNote message="This run does not exist (or was deleted)." />;
  if (error) return <ErrorNote message={error} />;
  if (!data) return <Loading />;
  const d = data;
  const failedCalls = d.llm_calls.filter((c) => c.status !== "ok").length;
  const link = "font-medium text-ink hover:text-violet-ink hover:underline";

  return (
    <>
      <PageHeader
        title={
          <span className="inline-flex flex-wrap items-center gap-3">
            {KIND[d.kind] ?? d.kind}
            <Pill tone={statusTone(d.status)}>{d.status}</Pill>
          </span>
        }
        note={
          <>
            <Link href={`/admin/workspaces/${d.workspace_id}`} className={link}>
              {d.workspace_name}
            </Link>
            {" · "}
            <Link href={`/admin/users/${d.user_id}`} className={link}>
              {d.owner_email}
            </Link>
            {" · "}
            {dateTime(d.started_at ?? d.created_at)}
          </>
        }
      />
      {d.status === "failed" && <WhyItFailed d={d} />}
      {d.text != null && (
        <Card title="Edit message">
          <p className="text-[15px] text-pretty text-ink">“{d.text}”</p>
        </Card>
      )}
      <Tiles>
        <StatTile label="Duration" value={duration(d.duration_s)} />
        <StatTile
          label="Model calls"
          value={num(d.llm_calls.length)}
          sub={failedCalls ? `${num(failedCalls)} failed` : undefined}
        />
        <StatTile
          label="Tokens in / out"
          value={`${compact(d.input_tokens)} / ${compact(d.output_tokens)}`}
        />
        <StatTile label="Cost" value={usd(d.cost_usd)} />
      </Tiles>
      <Card title="Steps" note="Times are from the start of the run.">
        <Steps d={d} />
      </Card>
      <Card title="Model calls">
        <Calls d={d} />
      </Card>
    </>
  );
}
