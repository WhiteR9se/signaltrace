import { Play } from "lucide-react";
import type { RunInput } from "../types";

interface Props {
  value: RunInput;
  onChange: (v: RunInput) => void;
  onSubmit: () => void;
  busy: boolean;
  error: string | null;
}

const field = "w-full border border-zinc-300 bg-white px-2 py-1.5 text-sm focus:border-zinc-900 focus:outline-none";

export default function InputForm({ value, onChange, onSubmit, busy, error }: Props) {
  const nameLen = value.company_name.trim().length;
  const intentLen = value.outreach_intent.trim().length;
  const valid = nameLen >= 1 && nameLen <= 120 && intentLen >= 5 && intentLen <= 500 && value.description.length <= 500;
  return (
    <form className="flex flex-col gap-3 p-3" onSubmit={(e) => { e.preventDefault(); if (valid && !busy) onSubmit(); }}>
      <label className="flex flex-col gap-1">
        <span className="text-xs font-medium text-zinc-700">Company name *</span>
        <input className={field} value={value.company_name} maxLength={120} placeholder="e.g. Stripe"
          onChange={(e) => onChange({ ...value, company_name: e.target.value })} />
      </label>
      <label className="flex flex-col gap-1">
        <span className="flex justify-between text-xs font-medium text-zinc-700">
          Description <span className="font-normal text-zinc-400">optional · {value.description.length}/500</span>
        </span>
        <textarea className={`${field} h-16 resize-none`} value={value.description} maxLength={500}
          placeholder="What they do, where they are"
          onChange={(e) => onChange({ ...value, description: e.target.value })} />
      </label>
      <label className="flex flex-col gap-1">
        <span className="flex justify-between text-xs font-medium text-zinc-700">
          Outreach intent * <span className="font-normal text-zinc-400">{intentLen}/500</span>
        </span>
        <textarea className={`${field} h-16 resize-none`} value={value.outreach_intent} maxLength={500}
          placeholder="Your pitch or reason for reaching out (min 5 chars)"
          onChange={(e) => onChange({ ...value, outreach_intent: e.target.value })} />
      </label>
      {error && <p className="border border-rose-300 bg-rose-50 px-2 py-1 text-xs text-rose-800">{error}</p>}
      <button type="submit" disabled={!valid || busy}
        className="flex items-center justify-center gap-2 border border-zinc-900 bg-zinc-900 px-3 py-2 font-mono text-xs font-medium uppercase tracking-wider text-white hover:bg-zinc-700 disabled:cursor-not-allowed disabled:border-zinc-300 disabled:bg-zinc-200 disabled:text-zinc-500">
        <Play size={14} /> {busy ? "Starting…" : "Execute agent pipeline"}
      </button>
    </form>
  );
}
