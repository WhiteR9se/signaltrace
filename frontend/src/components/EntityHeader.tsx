import { Check, Circle, Loader2, Pause, X } from "lucide-react";
import type { RunDetail } from "../types";
import { NODES, NODE_LABELS } from "../types";
import { pct, safeHref } from "../lib/format";
import { EC_LABEL, StatusBadge, Tag } from "./ui";
import type { StreamState } from "../lib/useRunStream";

function stepState(run: RunDetail, node: string): "done" | "active" | "paused" | "failed" | "todo" {
  const idx = NODES.indexOf(node as (typeof NODES)[number]);
  const last = run.last_completed_node ? NODES.indexOf(run.last_completed_node as (typeof NODES)[number]) : -1;
  if (idx <= last) return "done";
  if (idx === last + 1) {
    if (run.status === "RUNNING" || run.status === "QUEUED") return "active";
    if (run.status === "AWAITING_DISAMBIGUATION") return "paused";
    if (run.status === "FAILED" || run.status === "INTERRUPTED" || run.status === "UNVERIFIABLE_ENTITY") return "failed";
  }
  return "todo";
}

const ICON = {
  done: <Check size={12} className="text-emerald-700" />,
  active: <Loader2 size={12} className="animate-spin text-sky-700" />,
  paused: <Pause size={12} className="text-amber-700" />,
  failed: <X size={12} className="text-rose-700" />,
  todo: <Circle size={10} className="text-zinc-300" />,
};

export default function EntityHeader({ run, stream }: { run: RunDetail; stream: StreamState }) {
  const e = run.resolved_entity;
  const score = run.evidence_alignment_score;
  const href = e?.domain ? safeHref(`https://${e.domain}`) : undefined;
  return (
    <section className="border border-zinc-300 bg-white">
      <div className="flex flex-wrap items-start justify-between gap-3 px-4 py-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <h1 className="truncate text-lg font-semibold text-zinc-900">{e?.canonical_name ?? run.input_company_name}</h1>
            <StatusBadge status={run.status} />
          </div>
          <p className="mt-0.5 truncate text-xs text-zinc-600">
            {e ? <>{e.industry} · {e.hq_location}{href && <> · <a className="underline" href={href} target="_blank" rel="noreferrer noopener">{e.domain}</a></>}</>
               : <>Input: “{run.input.company_name}”{run.input.description ? ` — ${run.input.description}` : " (no description)"}</>}
          </p>
          <div className="mt-1.5 flex flex-wrap gap-1">
            {run.detected_edge_cases.map((ec) => <Tag key={ec} tone="amber">{ec} · {EC_LABEL[ec] ?? ec}</Tag>)}
            {run.input_profile?.suspected_typo && run.input_profile.canonical_candidate && (
              <Tag tone="violet">typo? “{run.input_profile.raw_name}” → {run.input_profile.canonical_candidate}</Tag>
            )}
          </div>
        </div>
        <div className="flex items-center gap-4 text-right">
          <div>
            <div className={`font-mono text-2xl font-semibold ${score == null ? "text-zinc-300" : score >= 0.9 ? "text-emerald-700" : score >= 0.7 ? "text-amber-700" : "text-rose-700"}`}>{pct(score)}</div>
            <div className="text-[10px] uppercase tracking-wide text-zinc-500">Evidence alignment</div>
          </div>
          <div className="font-mono text-[10px] leading-4 text-zinc-500">
            <div>{(run.total_duration_ms / 1000).toFixed(1)}s</div>
            <div>{run.total_tokens.toLocaleString()} tok</div>
            <div className={stream === "live" ? "text-sky-700" : stream === "reconnecting" ? "text-amber-700" : ""}>sse {stream}</div>
          </div>
        </div>
      </div>
      <ol className="grid grid-cols-7 border-t border-zinc-200">
        {NODES.map((n) => {
          const st = stepState(run, n);
          return (
            <li key={n} className={`flex items-center gap-1.5 border-r border-zinc-200 px-2 py-1.5 last:border-r-0 ${st === "active" ? "bg-sky-50" : st === "paused" ? "bg-amber-50" : st === "failed" ? "bg-rose-50" : ""}`}>
              {ICON[st]}
              <span className="font-mono text-[10px] text-zinc-500">{n}</span>
              <span className={`hidden truncate text-[11px] xl:inline ${st === "todo" ? "text-zinc-400" : "text-zinc-800"}`}>{NODE_LABELS[n]}</span>
            </li>
          );
        })}
      </ol>
    </section>
  );
}
