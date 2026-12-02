import { useState } from "react";
import type { Candidate, Gate } from "../types";
import { f2, f4, safeHref } from "../lib/format";

function Bar({ label, v, w }: { label: string; v: number; w?: number }) {
  return (
    <div className="grid grid-cols-[6.5rem_1fr_2.5rem] items-center gap-2 text-[11px]">
      <span className="text-zinc-600">{label}{w != null && <span className="ml-1 font-mono text-zinc-400">×{w}</span>}</span>
      <span className="h-1.5 bg-zinc-100"><span className="block h-1.5 bg-zinc-700" style={{ width: `${Math.round(v * 100)}%` }} /></span>
      <span className="text-right font-mono text-zinc-700">{f2(v)}</span>
    </div>
  );
}

export default function DisambiguationCard({ candidates, gate, onResolve }: { candidates: Candidate[]; gate: Gate | null; onResolve: (id: string) => Promise<void> }) {
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  return (
    <section className="border-2 border-amber-500 bg-amber-50/40">
      <header className="border-b border-amber-300 px-4 py-2">
        <h2 className="font-mono text-[11px] font-semibold uppercase tracking-wider text-amber-900">Human review required · entity ambiguous</h2>
        {gate && <p className="mt-0.5 text-xs text-amber-900">{gate.reason}{gate.tie_break_applied && " · tie-break applied"}</p>}
      </header>
      <div className="grid gap-3 p-3 md:grid-cols-2">
        {candidates.map((c) => (
          <article key={c.candidate_id} className="flex flex-col gap-2 border border-zinc-300 bg-white p-3">
            <div className="flex items-start justify-between gap-2">
              <div className="min-w-0">
                <div className="font-mono text-[10px] text-zinc-400">{c.candidate_id}</div>
                <h3 className="truncate font-semibold">{c.canonical_name}</h3>
                <p className="text-xs text-zinc-600">{c.industry} · {c.hq_location}{c.domain && ` · ${c.domain}`}</p>
              </div>
              <div className="text-right">
                <div className="font-mono text-lg font-semibold">{f4(c.s_total)}</div>
                <div className="text-[10px] uppercase text-zinc-500">S_total</div>
              </div>
            </div>
            <p className="text-xs text-zinc-700">{c.summary}</p>
            <div className="flex flex-col gap-1">
              <Bar label="Name match" v={c.name_match_score} w={gate?.weights.name} />
              <Bar label="Description" v={c.description_alignment_score} w={gate?.weights.desc} />
              <Bar label="Intent fit" v={c.intent_plausibility_score} w={gate?.weights.intent} />
              <Bar label="Web authority" v={c.web_authority_score} />
            </div>
            {c.supporting_urls.length > 0 && (
              <ul className="text-[11px]">
                {c.supporting_urls.slice(0, 3).map((u) => {
                  const h = safeHref(u);
                  return <li key={u} className="truncate">{h ? <a className="text-sky-800 underline" href={h} target="_blank" rel="noreferrer noopener">{u}</a> : u}</li>;
                })}
              </ul>
            )}
            <button type="button" disabled={busy != null} onClick={async () => {
              setBusy(c.candidate_id); setErr(null);
              try { await onResolve(c.candidate_id); } catch (e) { setErr((e as Error).message); setBusy(null); }
            }}
              className="mt-auto border border-zinc-900 bg-zinc-900 px-3 py-1.5 font-mono text-[11px] uppercase tracking-wider text-white hover:bg-zinc-700 disabled:opacity-50">
              {busy === c.candidate_id ? "Resuming…" : `This is the company → resume at N4`}
            </button>
          </article>
        ))}
      </div>
      {err && <p className="px-4 pb-3 text-xs text-rose-800">{err}</p>}
    </section>
  );
}
