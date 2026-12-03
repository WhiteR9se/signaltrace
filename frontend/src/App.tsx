import { useCallback, useEffect, useState } from "react";
import { KeyRound, Radar } from "lucide-react";
import { api, token } from "./api/client";
import type { RunInput, RunList } from "./types";
import { ACTIVE } from "./types";
import { useRunStream } from "./lib/useRunStream";
import { Panel } from "./components/ui";
import InputForm from "./components/InputForm";
import DemoPresets, { PRESETS } from "./components/DemoPresets";
import RunHistory from "./components/RunHistory";
import EntityHeader from "./components/EntityHeader";
import TelemetryConsole from "./components/TelemetryConsole";
import DisambiguationCard from "./components/DisambiguationCard";
import InterruptedBanner from "./components/InterruptedBanner";
import OutreachOutput from "./components/OutreachOutput";

export default function App() {
  const [form, setForm] = useState<RunInput>(PRESETS[0].input);
  const [runs, setRuns] = useState<RunList | null>(null);
  const [selected, setSelected] = useState<string | null>(() => new URLSearchParams(location.search).get("run"));
  const [submitting, setSubmitting] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [tokenDraft, setTokenDraft] = useState(token.get());
  const [showToken, setShowToken] = useState(false);

  const loadRuns = useCallback(async () => {
    try {
      setRuns(await api.listRuns());
    } catch (e) {
      setFormError((e as Error).message);
    }
  }, []);

  const { detail, events, state, error, resume } = useRunStream(selected, loadRuns);

  useEffect(() => { void loadRuns(); }, [loadRuns]);
  useEffect(() => {
    const anyActive = runs?.items.some((r) => ACTIVE.includes(r.status));
    if (!anyActive) return;
    const t = window.setInterval(loadRuns, 3000);
    return () => window.clearInterval(t);
  }, [runs, loadRuns]);

  const select = (id: string) => {
    setSelected(id);
    const u = new URL(location.href);
    u.searchParams.set("run", id);
    history.replaceState(null, "", u);
  };

  const submit = async () => {
    setSubmitting(true);
    setFormError(null);
    try {
      const r = await api.createRun({ ...form, description: form.description.trim() });
      select(r.run_id);
      void loadRuns();
    } catch (e) {
      setFormError((e as Error).message);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="flex h-screen flex-col bg-zinc-100 font-sans text-zinc-900">
      <header className="flex items-center justify-between border-b border-zinc-300 bg-white px-4 py-2">
        <div className="flex items-center gap-2">
          <Radar size={18} />
          <span className="font-semibold tracking-tight">SignalTrace</span>
          <span className="font-mono text-[10px] text-zinc-500">grounded GTM outreach · auditable agent · </span>
          <span className="font-mono text-[10px] text-red-500">FOR DEMO PURPOSES ONLY -[USE "1b07621c744a88433eb8da667b566401" AS DUMMY ACCESS TOKEN FOR TESTING]  </span> 
        </div>
        <div className="flex items-center gap-2">
          {showToken && (
            <form className="flex items-center gap-1" onSubmit={(e) => { e.preventDefault(); token.set(tokenDraft); setShowToken(false); void loadRuns(); }}>
              <input type="password" value={tokenDraft} onChange={(e) => setTokenDraft(e.target.value)} placeholder="access token"
                className="border border-zinc-300 px-2 py-0.5 font-mono text-xs" />
              <button className="border border-zinc-900 px-2 py-0.5 font-mono text-[10px] uppercase">Save</button>
            </form>
          )}
          <button type="button" title="Access token" onClick={() => setShowToken(!showToken)} className="text-zinc-500 hover:text-zinc-900"><KeyRound size={15} /></button>
        </div>
      </header>

      <div className="flex min-h-0 flex-1">
        <aside className="flex w-[340px] shrink-0 flex-col gap-3 overflow-y-auto border-r border-zinc-300 bg-zinc-50 p-3">
          <Panel title="New run"><InputForm value={form} onChange={setForm} onSubmit={submit} busy={submitting} error={formError} /></Panel>
          <Panel title="Demo presets"><DemoPresets onPick={(i) => { setForm(i); setFormError(null); }} /></Panel>
          <Panel title="Run history" className="flex min-h-[240px] flex-1 flex-col"><RunHistory runs={runs} selected={selected} onSelect={select} /></Panel>
        </aside>

        <main className="flex min-w-0 flex-1 flex-col gap-3 overflow-y-auto p-3">
          {!selected && (
            <div className="m-auto max-w-md text-center text-sm text-zinc-600">
              <Radar size={28} className="mx-auto mb-2 text-zinc-400" />
              Pick a demo preset or type a company, then <b>Execute</b>. Every search, decision and claim check streams into the telemetry console.
            </div>
          )}
          {selected && error && !detail && <p className="border border-rose-300 bg-rose-50 p-3 text-sm text-rose-800">{error}</p>}
          {selected && detail && (
            <>
              <EntityHeader run={detail} stream={state} />
              {detail.status === "AWAITING_DISAMBIGUATION" && (
                <DisambiguationCard candidates={detail.candidates} gate={detail.gate}
                  onResolve={async (cid) => { await api.resolve(detail.id, cid); await resume(); void loadRuns(); }} />
              )}
              {(detail.status === "INTERRUPTED" || detail.status === "FAILED") && (
                <InterruptedBanner run={detail} onRetry={async () => { await api.retry(detail.id); await resume(); void loadRuns(); }} />
              )}
              {detail.status === "UNVERIFIABLE_ENTITY" && (
                <section className="border-2 border-rose-600 bg-rose-50 px-4 py-3">
                  <h2 className="font-mono text-[11px] font-semibold uppercase tracking-wider text-rose-900">Circuit breaker · unverifiable entity</h2>
                  <p className="mt-1 text-sm">{detail.error_reason ?? detail.gate?.reason}</p>
                  <p className="mt-1 text-xs text-zinc-600">No draft was generated: SignalTrace never writes outreach for a company it cannot verify. Check the spelling or add a description.</p>
                </section>
              )}
              <div className="grid min-h-0 gap-3 2xl:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
                <div className="order-2 h-[560px] min-h-0 2xl:order-1 2xl:h-auto 2xl:max-h-[calc(100vh-15rem)]"><TelemetryConsole events={events} /></div>
                <div className="order-1 min-w-0 2xl:order-2">
                  {detail.output ? <OutreachOutput run={detail} /> : ACTIVE.includes(detail.status) && (
                    <div className="border border-dashed border-zinc-300 bg-white p-6 text-center text-sm text-zinc-500">Draft appears after N7 verifies every claim.</div>
                  )}
                </div>
              </div>
            </>
          )}
        </main>
      </div>
    </div>
  );
}
