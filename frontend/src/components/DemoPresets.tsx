import type { RunInput } from "../types";

export const PRESETS: { label: string; tag: string; input: RunInput }[] = [
  { label: "Stripe", tag: "Happy path", input: { company_name: "Stripe", description: "Online payments infrastructure for internet businesses", outreach_intent: "Selling on-call incident management tooling to platform engineering teams" } },
  { label: "Google Systems", tag: "EC-1 homonym", input: { company_name: "Google Systems", description: "IT networking vendor in Pune, India", outreach_intent: "Offering B2B managed cloud backup partnerships" } },
  { label: "Linear", tag: "EC-2 no description", input: { company_name: "Linear", description: "", outreach_intent: "Selling DevTools analytics" } },
  { label: "Sonwflake", tag: "EC-3 typo", input: { company_name: "Sonwflake", description: "Cloud data warehousing platform", outreach_intent: "Selling GPU observability tooling" } },
  { label: "Apex Precision Castings", tag: "EC-4 low signal", input: { company_name: "Apex Precision Castings", description: "Precision metal casting foundry serving aerospace OEMs", outreach_intent: "Offering predictive maintenance for CNC machining lines" } },
];

export default function DemoPresets({ onPick }: { onPick: (i: RunInput) => void }) {
  return (
    <div className="flex flex-col">
      {PRESETS.map((p) => (
        <button key={p.label} type="button" onClick={() => onPick(p.input)}
          className="flex items-center justify-between gap-2 border-b border-zinc-200 px-3 py-2 text-left text-sm last:border-b-0 hover:bg-zinc-50 focus:bg-zinc-100 focus:outline-none">
          <span className="truncate">{p.label}</span>
          <span className="shrink-0 font-mono text-[10px] text-zinc-500">{p.tag}</span>
        </button>
      ))}
    </div>
  );
}
