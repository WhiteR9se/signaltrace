import type { ReactNode } from "react";
import type { RunStatus } from "../types";

export function Panel({ title, right, children, className = "" }: { title: string; right?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={`border border-zinc-300 bg-white ${className}`}>
      <header className="flex items-center justify-between gap-2 border-b border-zinc-300 px-3 py-2">
        <h2 className="font-mono text-[11px] font-medium uppercase tracking-wider text-zinc-600">{title}</h2>
        {right}
      </header>
      {children}
    </section>
  );
}

const STATUS_STYLE: Record<RunStatus, string> = {
  QUEUED: "border-zinc-400 text-zinc-700 bg-zinc-100",
  RUNNING: "border-sky-600 text-sky-800 bg-sky-50",
  AWAITING_DISAMBIGUATION: "border-amber-600 text-amber-800 bg-amber-50",
  COMPLETED: "border-emerald-600 text-emerald-800 bg-emerald-50",
  UNVERIFIABLE_ENTITY: "border-rose-600 text-rose-800 bg-rose-50",
  INTERRUPTED: "border-orange-600 text-orange-800 bg-orange-50",
  FAILED: "border-rose-700 text-rose-900 bg-rose-50",
};
const STATUS_LABEL: Record<RunStatus, string> = {
  QUEUED: "QUEUED", RUNNING: "RUNNING", AWAITING_DISAMBIGUATION: "PAUSED · HITL", COMPLETED: "COMPLETED",
  UNVERIFIABLE_ENTITY: "UNVERIFIABLE", INTERRUPTED: "INTERRUPTED", FAILED: "FAILED",
};

export function StatusBadge({ status }: { status: RunStatus }) {
  return (
    <span className={`inline-flex items-center gap-1 border px-1.5 py-0.5 font-mono text-[10px] font-medium ${STATUS_STYLE[status]}`}>
      {status === "RUNNING" && <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-sky-600" />}
      {STATUS_LABEL[status]}
    </span>
  );
}

export function Tag({ children, tone = "zinc" }: { children: ReactNode; tone?: "zinc" | "amber" | "violet" | "emerald" | "rose" }) {
  const t = {
    zinc: "border-zinc-300 text-zinc-700",
    amber: "border-amber-500 text-amber-800",
    violet: "border-violet-500 text-violet-800",
    emerald: "border-emerald-600 text-emerald-800",
    rose: "border-rose-600 text-rose-800",
  }[tone];
  return <span className={`inline-block border px-1.5 py-0.5 font-mono text-[10px] ${t}`}>{children}</span>;
}

export const EC_LABEL: Record<string, string> = {
  "EC-1": "Homonym collision", "EC-2": "Sparse input", "EC-3": "Auto-corrected typo",
  "EC-4": "Low-signal fallback", "EC-5": "Unverifiable entity",
};
