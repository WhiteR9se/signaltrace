import { useState } from "react";
import type { RunList, RunStatus } from "../types";
import { ago, pct } from "../lib/format";
import { StatusBadge } from "./ui";

const FILTERS: { key: RunStatus | "ALL"; label: string }[] = [
  { key: "ALL", label: "All" }, { key: "COMPLETED", label: "Done" }, { key: "AWAITING_DISAMBIGUATION", label: "Paused" },
  { key: "RUNNING", label: "Running" }, { key: "FAILED", label: "Failed" }, { key: "INTERRUPTED", label: "Interrupted" },
  { key: "UNVERIFIABLE_ENTITY", label: "Unverifiable" },
];

export default function RunHistory({ runs, selected, onSelect }: { runs: RunList | null; selected: string | null; onSelect: (id: string) => void }) {
  const [filter, setFilter] = useState<RunStatus | "ALL">("ALL");
  if (!runs) return <p className="p-3 text-xs text-zinc-500">Loading…</p>;
  const items = runs.items.filter((r) => filter === "ALL" || r.status === filter);
  const completed = runs.items.filter((r) => r.evidence_alignment_score != null);
  const avg = completed.length ? completed.reduce((a, r) => a + (r.evidence_alignment_score ?? 0), 0) / completed.length : null;
  return (
    <div className="flex min-h-0 flex-col">
      <div className="grid grid-cols-3 border-b border-zinc-200 text-center">
        {[["Runs", String(runs.total)], ["Completed", String(runs.counts.COMPLETED ?? 0)], ["Avg align", pct(avg)]].map(([k, v]) => (
          <div key={k} className="border-r border-zinc-200 px-2 py-2 last:border-r-0">
            <div className="font-mono text-base font-medium text-zinc-900">{v}</div>
            <div className="text-[10px] uppercase tracking-wide text-zinc-500">{k}</div>
          </div>
        ))}
      </div>
      <div className="flex flex-wrap gap-1 border-b border-zinc-200 px-3 py-2">
        {FILTERS.filter((f) => f.key === "ALL" || (runs.counts[f.key as RunStatus] ?? 0) > 0).map((f) => (
          <button key={f.key} type="button" onClick={() => setFilter(f.key)}
            className={`border px-1.5 py-0.5 font-mono text-[10px] ${filter === f.key ? "border-zinc-900 bg-zinc-900 text-white" : "border-zinc-300 text-zinc-600 hover:border-zinc-500"}`}>
            {f.label}{f.key !== "ALL" && ` ${runs.counts[f.key as RunStatus] ?? 0}`}
          </button>
        ))}
      </div>
      <ul className="min-h-0 overflow-y-auto">
        {items.length === 0 && <li className="p-3 text-xs text-zinc-500">No runs yet. Pick a preset above.</li>}
        {items.map((r, i) => (
          <li key={r.id}>
            <button type="button" onClick={() => onSelect(r.id)}
              className={`flex w-full flex-col gap-1 border-b border-zinc-200 px-3 py-2 text-left hover:bg-zinc-50 ${selected === r.id ? "bg-zinc-100" : ""}`}>
              <div className="flex items-center justify-between gap-2">
                <span className="truncate text-sm">
                  <span className="mr-1 font-mono text-[10px] text-zinc-400">#{String(runs.total - i).padStart(2, "0")}</span>
                  {r.canonical_name ?? r.input_company_name}
                </span>
                <StatusBadge status={r.status} />
              </div>
              <div className="flex items-center gap-2 font-mono text-[10px] text-zinc-500">
                <span>{ago(r.created_at)}</span>
                {r.detected_edge_cases.map((e) => <span key={e} className="text-amber-700">{e}</span>)}
                {r.evidence_alignment_score != null && <span className="ml-auto text-emerald-700">align {pct(r.evidence_alignment_score)}</span>}
              </div>
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}
