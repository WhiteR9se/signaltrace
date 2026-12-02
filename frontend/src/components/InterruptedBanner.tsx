import { RotateCcw } from "lucide-react";
import { useState } from "react";
import type { RunDetail } from "../types";
import { NODES } from "../types";

export default function InterruptedBanner({ run, onRetry }: { run: RunDetail; onRetry: () => Promise<void> }) {
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const last = run.last_completed_node;
  const next = last ? NODES[Math.min(NODES.indexOf(last as (typeof NODES)[number]) + 1, NODES.length - 1)] : "N1";
  const interrupted = run.status === "INTERRUPTED";
  return (
    <section className={`flex flex-wrap items-center justify-between gap-3 border-2 px-4 py-3 ${interrupted ? "border-orange-500 bg-orange-50" : "border-rose-600 bg-rose-50"}`}>
      <div className="min-w-0">
        <h2 className="font-mono text-[11px] font-semibold uppercase tracking-wider">{interrupted ? "Run interrupted" : "Run failed"}</h2>
        <p className="mt-0.5 break-words text-sm text-zinc-800">{run.error_reason ?? "Unknown error"}</p>
        <p className="mt-0.5 font-mono text-[11px] text-zinc-600">Last checkpoint: {last ?? "none"} · retry resumes at {next}; completed nodes are not re-run.</p>
        {err && <p className="mt-1 text-xs text-rose-800">{err}</p>}
      </div>
      <button type="button" disabled={busy} onClick={async () => {
        setBusy(true); setErr(null);
        try { await onRetry(); } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
      }}
        className="flex items-center gap-2 border border-zinc-900 bg-zinc-900 px-3 py-1.5 font-mono text-[11px] uppercase tracking-wider text-white hover:bg-zinc-700 disabled:opacity-50">
        <RotateCcw size={13} /> {busy ? "Retrying…" : `Retry from ${next}`}
      </button>
    </section>
  );
}
