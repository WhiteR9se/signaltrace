import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api/client";
import type { RunDetail, TelemetryEvent } from "../types";

// Events that change the structured panels; on these we re-read the run detail.
const REFRESH_ON = new Set([
  "INPUT_PROFILED", "CANDIDATES_SCORED", "ENTITY_LOCKED", "DISAMBIGUATION_REQUIRED", "CIRCUIT_BREAKER_TRIGGERED",
  "HOOK_SELECTED", "DRAFT_SYNTHESIZED", "PROVENANCE_AUDITED", "RUN_COMPLETED", "RUN_FAILED", "NODE_RESUMED",
  "SYSTEM_RECOVERY_RECONCILED", "HUMAN_DISAMBIGUATION_CONFIRMED",
]);

export type StreamState = "idle" | "connecting" | "live" | "reconnecting" | "closed";

/**
 * Loads a run, then streams its telemetry over SSE.
 * Client half of the gap-free contract: a `seen` set + high-water mark drop duplicates, and every
 * (re)connect asks the server for events after the last sequence number actually rendered.
 */
export function useRunStream(runId: string | null, onChange?: () => void) {
  const [detail, setDetail] = useState<RunDetail | null>(null);
  const [events, setEvents] = useState<TelemetryEvent[]>([]);
  const [state, setState] = useState<StreamState>("idle");
  const [error, setError] = useState<string | null>(null);
  const seen = useRef<Set<number>>(new Set());
  const lastSeq = useRef(0);
  const es = useRef<EventSource | null>(null);
  const retryTimer = useRef<number | null>(null);
  const refreshTimer = useRef<number | null>(null);
  const generation = useRef(0);
  const onChangeRef = useRef(onChange);
  onChangeRef.current = onChange;

  const refresh = useCallback(async () => {
    if (!runId) return;
    const gen = generation.current;
    try {
      const d = await api.getRun(runId);
      if (gen !== generation.current) return;
      setDetail(d);
      ingest(d.events);
    } catch (e) {
      setError((e as Error).message);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runId]);

  const scheduleRefresh = useCallback(() => {
    if (refreshTimer.current) return;
    refreshTimer.current = window.setTimeout(() => {
      refreshTimer.current = null;
      void refresh();
      onChangeRef.current?.();
    }, 150);
  }, [refresh]);

  function ingest(batch: TelemetryEvent[]) {
    const fresh = batch.filter((e) => !seen.current.has(e.sequence_num));
    if (!fresh.length) return;
    fresh.forEach((e) => {
      seen.current.add(e.sequence_num);
      lastSeq.current = Math.max(lastSeq.current, e.sequence_num);
    });
    setEvents((prev) => [...prev, ...fresh].sort((a, b) => a.sequence_num - b.sequence_num));
  }

  const closeStream = () => {
    es.current?.close();
    es.current = null;
    if (retryTimer.current) window.clearTimeout(retryTimer.current);
    retryTimer.current = null;
  };

  const connect = useCallback(() => {
    if (!runId) return;
    closeStream();
    const gen = generation.current;
    setState((s) => (s === "live" || s === "reconnecting" ? "reconnecting" : "connecting"));
    const source = new EventSource(api.streamUrl(runId, lastSeq.current));
    es.current = source;
    source.onopen = () => gen === generation.current && setState("live");
    source.addEventListener("telemetry", (msg) => {
      if (gen !== generation.current) return;
      const ev = JSON.parse((msg as MessageEvent).data) as TelemetryEvent;
      ingest([ev]);
      if (REFRESH_ON.has(ev.event_type)) scheduleRefresh();
    });
    source.addEventListener("end", () => {
      if (gen !== generation.current) return;
      source.close(); // stop the browser's automatic reconnect: run is terminal or paused
      setState("closed");
      scheduleRefresh();
    });
    source.onerror = () => {
      if (gen !== generation.current) return;
      if (source.readyState === EventSource.CLOSED) {
        // browser gave up (e.g. server restart): reconnect ourselves from the watermark
        setState("reconnecting");
        retryTimer.current = window.setTimeout(connect, 1500);
      } else {
        setState("reconnecting"); // browser retries itself, sending Last-Event-ID
      }
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runId, scheduleRefresh]);

  useEffect(() => {
    generation.current += 1;
    seen.current = new Set();
    lastSeq.current = 0;
    setEvents([]);
    setDetail(null);
    setError(null);
    closeStream();
    if (!runId) {
      setState("idle");
      return;
    }
    void refresh().then(connect);
    return () => {
      generation.current += 1;
      closeStream();
      if (refreshTimer.current) window.clearTimeout(refreshTimer.current);
      refreshTimer.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runId]);

  /** After resolve / retry the run is live again: re-open the stream from the watermark. */
  const resume = useCallback(async () => {
    await refresh();
    connect();
  }, [refresh, connect]);

  return { detail, events, state, error, refresh, resume, lastSeq: lastSeq.current };
}
