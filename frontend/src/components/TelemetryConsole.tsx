import { ChevronDown, ChevronRight } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import type { Level, TelemetryEvent } from "../types";
import { LEVELS } from "../types";
import { elapsed } from "../lib/format";
import { Panel } from "./ui";

const LEVEL_STYLE: Record<Level, string> = {
  INFO: "text-zinc-500", TOOL: "text-sky-700", LLM: "text-violet-700", DECISION: "text-amber-700",
  VERIFY: "text-emerald-700", SECURITY: "text-rose-700", HALT: "text-white bg-rose-700 px-1",
};

function Row({ ev }: { ev: TelemetryEvent }) {
  const [open, setOpen] = useState(false);
  const hasDetail = ev.payload != null || (ev.metrics && Object.keys(ev.metrics).length > 0);
  return (
    <li className="border-b border-zinc-100">
      <button type="button" disabled={!hasDetail} onClick={() => setOpen(!open)}
        className="grid w-full grid-cols-[2.2rem_4.2rem_3.6rem_4.6rem_minmax(0,1fr)] items-baseline gap-2 px-3 py-1 text-left font-mono text-[11px] hover:bg-zinc-50 disabled:cursor-default">
        <span className="text-zinc-400">{ev.sequence_num}</span>
        <span className="text-zinc-400">{elapsed(ev.elapsed_ms)}</span>
        <span className="text-zinc-500">{ev.node}</span>
        <span className={`font-medium ${LEVEL_STYLE[ev.level]}`}>{ev.level}</span>
        <span className="flex min-w-0 items-baseline gap-1">
          {hasDetail ? (open ? <ChevronDown size={11} className="shrink-0" /> : <ChevronRight size={11} className="shrink-0" />) : <span className="w-[11px]" />}
          <span className="shrink-0 font-medium text-zinc-800">{ev.event_type}</span>
          <span className="truncate font-sans text-zinc-600">{ev.summary}</span>
        </span>
      </button>
      {open && (
        <pre className="mx-3 mb-2 max-h-80 overflow-auto border border-zinc-200 bg-zinc-50 p-2 font-mono text-[10px] leading-4 text-zinc-700">
          {JSON.stringify({ metrics: ev.metrics, payload: ev.payload }, null, 2)}
        </pre>
      )}
    </li>
  );
}

export default function TelemetryConsole({ events }: { events: TelemetryEvent[] }) {
  const [active, setActive] = useState<Set<Level>>(new Set(LEVELS));
  const [follow, setFollow] = useState(true);
  const box = useRef<HTMLDivElement>(null);
  const shown = useMemo(() => events.filter((e) => active.has(e.level)), [events, active]);
  const counts = useMemo(() => {
    const c: Partial<Record<Level, number>> = {};
    events.forEach((e) => (c[e.level] = (c[e.level] ?? 0) + 1));
    return c;
  }, [events]);

  useEffect(() => {
    if (follow && box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [shown.length, follow]);

  const toggle = (l: Level) => {
    const n = new Set(active);
    if (n.has(l)) n.delete(l);
    else n.add(l);
    setActive(n);
  };

  return (
    <Panel title={`Telemetry · ${events.length} events`} className="flex min-h-0 flex-col"
      right={
        <div className="flex flex-wrap items-center gap-1">
          {LEVELS.map((l) => (
            <button key={l} type="button" onClick={() => toggle(l)}
              className={`border px-1 py-0.5 font-mono text-[9px] ${active.has(l) ? "border-zinc-700 text-zinc-800" : "border-zinc-200 text-zinc-300 line-through"}`}>
              {l} {counts[l] ?? 0}
            </button>
          ))}
          <label className="ml-1 flex items-center gap-1 font-mono text-[9px] text-zinc-500">
            <input type="checkbox" checked={follow} onChange={(e) => setFollow(e.target.checked)} /> follow
          </label>
        </div>
      }>
      <div ref={box} className="min-h-0 flex-1 overflow-y-auto"
        onScroll={(e) => {
          const t = e.currentTarget;
          const atBottom = t.scrollHeight - t.scrollTop - t.clientHeight < 24;
          if (atBottom !== follow) setFollow(atBottom);
        }}>
        {shown.length === 0 ? <p className="p-3 text-xs text-zinc-500">Waiting for events…</p> : <ul>{shown.map((e) => <Row key={e.sequence_num} ev={e} />)}</ul>}
      </div>
    </Panel>
  );
}
