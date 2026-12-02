import { Check, Copy } from "lucide-react";
import { useState } from "react";
import type { RunDetail, VerifiedSignal } from "../types";
import { copyText, pct, safeHref } from "../lib/format";
import { Panel, Tag } from "./ui";

function CopyBtn({ label, text }: { label: string; text: string }) {
  const [ok, setOk] = useState(false);
  return (
    <button type="button" onClick={async () => { if (await copyText(text)) { setOk(true); window.setTimeout(() => setOk(false), 1200); } }}
      className="flex items-center gap-1 border border-zinc-300 px-2 py-1 font-mono text-[10px] uppercase tracking-wide text-zinc-700 hover:border-zinc-700">
      {ok ? <Check size={11} className="text-emerald-700" /> : <Copy size={11} />} {ok ? "Copied" : label}
    </button>
  );
}

const STATUS_TONE = { SUPPORTED: "emerald", PARTIALLY_SUPPORTED: "amber", UNSUPPORTED: "rose" } as const;
const TIER_LABEL = { TIER_1_EVENT: "T1 event", TIER_2_HIRING: "T2 hiring", TIER_3_POSITIONING: "T3 positioning" };

function Cited({ text }: { text: string }) {
  const parts = text.split(/(\[S\d+\])/g);
  return <>{parts.map((p, i) => (/^\[S\d+\]$/.test(p) ? <sup key={i} className="mx-0.5 font-mono text-[10px] text-sky-800">{p}</sup> : <span key={i}>{p}</span>))}</>;
}

function Ledger({ signals, primary, secondary }: { signals: VerifiedSignal[]; primary: string | null; secondary: string | null }) {
  return (
    <ul className="divide-y divide-zinc-200">
      {signals.map((s) => {
        const h = safeHref(s.source_url);
        return (
          <li key={s.id} className="px-3 py-2 text-xs">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="font-mono font-semibold">{s.id}</span>
              <Tag>{TIER_LABEL[s.tier]}</Tag>
              {s.id === primary && <Tag tone="emerald">primary hook</Tag>}
              {s.id === secondary && <Tag tone="violet">secondary</Tag>}
              {s.is_historical && <Tag tone="amber">historical</Tag>}
              <span className="ml-auto font-mono text-[10px] text-zinc-500">rank {s.rank_score.toFixed(3)} · {s.source_authority}{s.published_at && ` · ${s.published_at.slice(0, 10)}`}</span>
            </div>
            <blockquote className="mt-1 border-l-2 border-zinc-300 pl-2 text-zinc-700">“{s.quote_snippet}”</blockquote>
            <div className="mt-0.5 truncate font-mono text-[10px]">{h ? <a className="text-sky-800 underline" href={h} target="_blank" rel="noreferrer noopener">{s.source_url}</a> : <span className="text-zinc-500">{s.source_url}</span>}</div>
            {s.conflict_note && <p className="mt-0.5 text-[11px] text-amber-800">{s.conflict_note}</p>}
          </li>
        );
      })}
    </ul>
  );
}

export default function OutreachOutput({ run }: { run: RunDetail }) {
  const [cited, setCited] = useState(false);
  const [subject, setSubject] = useState<"a" | "b">("a");
  const out = run.output;
  if (!out) return null;
  const d = out.draft;
  const subj = subject === "a" ? d.subject_a : d.subject_b;
  const body = cited ? d.email_body_cited : d.email_body_clean;
  const words = d.email_body_clean.split(/\s+/).filter(Boolean).length;
  return (
    <div className="flex flex-col gap-3">
      <Panel title={`Outreach draft · ${words} words`}
        right={
          <div className="flex items-center gap-1">
            <div className="flex border border-zinc-300">
              {(["clean", "cited"] as const).map((m) => (
                <button key={m} type="button" onClick={() => setCited(m === "cited")}
                  className={`px-2 py-0.5 font-mono text-[10px] uppercase ${(m === "cited") === cited ? "bg-zinc-900 text-white" : "text-zinc-600"}`}>{m}</button>
              ))}
            </div>
            <CopyBtn label="Subject" text={subj} />
            <CopyBtn label="Email" text={`Subject: ${subj}\n\n${d.email_body_clean}`} />
            <CopyBtn label="LinkedIn" text={d.linkedin_note} />
          </div>
        }>
        <div className="flex flex-col gap-3 p-4">
          <div className="flex items-center gap-2 text-sm">
            <span className="font-mono text-[10px] uppercase text-zinc-500">Subject</span>
            {(["a", "b"] as const).map((k) => (
              <button key={k} type="button" onClick={() => setSubject(k)}
                className={`border px-2 py-0.5 text-left text-sm ${subject === k ? "border-zinc-900" : "border-zinc-200 text-zinc-500"}`}>
                <span className="mr-1 font-mono text-[10px] uppercase">{k}</span>{k === "a" ? d.subject_a : d.subject_b}
              </button>
            ))}
          </div>
          <div className="whitespace-pre-wrap border border-zinc-200 bg-zinc-50 p-3 text-sm leading-6 text-zinc-900">{cited ? <Cited text={body} /> : body}</div>
          <div>
            <div className="mb-1 font-mono text-[10px] uppercase text-zinc-500">LinkedIn note · {d.linkedin_note.length}/300</div>
            <p className="border border-zinc-200 bg-zinc-50 p-2 text-sm">{d.linkedin_note}</p>
          </div>
          <p className="text-xs text-zinc-600"><span className="font-mono text-[10px] uppercase text-zinc-500">Hook rationale · </span>{d.hook_rationale}</p>
          {[...d.constraint_warnings, ...out.warnings].length > 0 && (
            <ul className="border border-amber-300 bg-amber-50 p-2 text-xs text-amber-900">
              {[...d.constraint_warnings, ...out.warnings].map((w) => <li key={w}>⚠ {w}</li>)}
            </ul>
          )}
          <p className="border-t border-zinc-200 pt-2 text-[11px] italic text-zinc-500">{out.grounding_disclaimer}</p>
        </div>
      </Panel>

      <Panel title={`Claim audit · alignment ${pct(out.evidence_alignment_score)}${run.audit_retry_count ? ` · ${run.audit_retry_count} remediation pass` : ""}`}>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-zinc-200 font-mono text-[10px] uppercase text-zinc-500">
              <tr><th className="px-3 py-1.5">Claim</th><th className="px-2">Source</th><th className="px-2">Status</th><th className="px-2">Conf.</th><th className="px-2">Action</th><th className="px-3">Rationale</th></tr>
            </thead>
            <tbody>
              {out.claims.map((c) => (
                <tr key={c.claim_id} className={`border-b border-zinc-100 align-top ${out.pruned_claim_ids.includes(c.claim_id) ? "opacity-50 line-through" : ""}`}>
                  <td className="px-3 py-1.5"><span className="mr-1 font-mono text-zinc-400">{c.claim_id}</span>{c.claim_text}</td>
                  <td className="px-2 py-1.5 font-mono">{c.source_id ?? "—"}</td>
                  <td className="px-2 py-1.5"><Tag tone={STATUS_TONE[c.verification_status]}>{c.verification_status}</Tag></td>
                  <td className="px-2 py-1.5 font-mono">{c.confidence.toFixed(2)}</td>
                  <td className="px-2 py-1.5 font-mono">{c.action}</td>
                  <td className="px-3 py-1.5 text-zinc-600">{c.rationale}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Panel>

      <Panel title={`Source ledger · ${run.verified_signals.length} verified signals`}>
        <Ledger signals={run.verified_signals} primary={out.primary_hook_id} secondary={out.secondary_hook_id} />
      </Panel>
    </div>
  );
}
