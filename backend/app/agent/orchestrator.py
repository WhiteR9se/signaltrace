"""Checkpointable 7-node state machine + HITL / retry resumption (SRS §3, §4; TDR C2/C3/C7, D*)."""
from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Optional

from app import database
from app.agent import nodes
from app.config import MAX_AUDIT_RETRIES, MAX_CONCURRENT_RUNS, MAX_PENDING_RUNS, get_settings
from app.models import Run
from app.schemas import (
    InputProfile,
    OutreachDraftCandidate,
    ScoredCandidate,
    SearchResult,
    SourceDocument,
    VerifiedSignal,
)
from app.telemetry import Redactor, get_emitter

log = logging.getLogger("signaltrace")
NODE_ORDER = ["N1", "N2", "N3", "N4", "N5", "N6", "N7"]


class OrchestratorBusy(RuntimeError):
    pass


@dataclass
class Services:
    llm: Any
    search: Any
    scraper: Any


def default_services() -> Services:
    from app.tools.llm import AnthropicStructuredClient, LLMError
    from app.tools.scraper import SafeScraper
    from app.tools.search import SearchError, TavilySearchClient

    s = get_settings()

    class _Lazy:
        """Build real clients on first use so a missing key fails the run, not the server."""

        def __init__(self, factory, err):
            self._f, self._o, self._err = factory, None, err

        def __getattr__(self, name):
            if self._o is None:
                self._o = self._f()
            return getattr(self._o, name)

    return Services(
        llm=_Lazy(lambda: AnthropicStructuredClient(s.ANTHROPIC_API_KEY, s.ANTHROPIC_MODEL), LLMError),
        search=_Lazy(lambda: TavilySearchClient(s.TAVILY_API_KEY), SearchError),
        scraper=SafeScraper(),
    )


def _next_node(last: Optional[str]) -> Optional[str]:
    if last is None:
        return "N1"
    i = NODE_ORDER.index(last)
    return NODE_ORDER[i + 1] if i + 1 < len(NODE_ORDER) else None


def _loads(s: Optional[str], default=None):
    return json.loads(s) if s else default


class Orchestrator:
    def __init__(self, services: Services | None = None, emitter=None, stop_after: str | None = None):
        self._services = services
        self._emitter = emitter
        self.stop_after = stop_after  # test knob
        self.sem = asyncio.Semaphore(MAX_CONCURRENT_RUNS)
        self.tasks: dict[str, asyncio.Task] = {}

    @property
    def services(self) -> Services:
        if self._services is None:
            self._services = default_services()
        return self._services

    @property
    def emitter(self):
        return self._emitter or get_emitter()

    def emit(self, *a, **kw):
        return self.emitter.emit(*a, **kw)

    # ------------------------------------------------------------------ scheduling
    def pending(self) -> int:
        return sum(1 for t in self.tasks.values() if not t.done())

    def ensure_capacity(self) -> None:
        if self.pending() >= MAX_PENDING_RUNS:
            raise OrchestratorBusy(f"{MAX_PENDING_RUNS} runs already pending")

    def submit(self, run_id: str) -> asyncio.Task:
        existing = self.tasks.get(run_id)
        if existing and not existing.done():
            return existing
        t = asyncio.create_task(self._guarded(run_id), name=f"run-{run_id}")
        self.tasks[run_id] = t
        t.add_done_callback(lambda _t: None)
        return t

    async def wait(self, run_id: str) -> None:
        t = self.tasks.get(run_id)
        if t:
            await t

    async def shutdown(self) -> None:
        live = [t for t in self.tasks.values() if not t.done()]
        for t in live:
            t.cancel()
        if live:
            await asyncio.gather(*live, return_exceptions=True)

    # ------------------------------------------------------------------ persistence
    async def _update(self, run_id: str, **cols) -> None:
        async with database.session() as s:
            r = await s.get(Run, run_id)
            for k, v in cols.items():
                setattr(r, k, v)
            await s.commit()

    async def _load(self, run_id: str) -> Run:
        async with database.session() as s:
            r = await s.get(Run, run_id)
            if r is None:
                raise KeyError(run_id)
            s.expunge(r)
            return r

    # ------------------------------------------------------------------ execution
    async def _guarded(self, run_id: str) -> None:
        try:
            async with self.sem:
                await self._execute(run_id)
        except asyncio.CancelledError:
            # graceful shutdown: checkpoint survives; mark INTERRUPTED so the UI offers resume
            try:
                await self._update(run_id, status="INTERRUPTED", error_reason="Server shut down during active execution")
            except Exception:  # noqa: BLE001
                pass
            raise

    async def _execute(self, run_id: str) -> None:
        run = await self._load(run_id)
        started_node = _next_node(run.last_completed_node)
        await self._update(run_id, status="RUNNING", error_reason=None)
        if run.last_completed_node:
            await self.emit(run_id, "SYSTEM", "INFO", "NODE_RESUMED",
                            f"Resuming from checkpoint: last completed {run.last_completed_node}; entering {started_node}",
                            payload={"last_completed_node": run.last_completed_node, "entering": started_node})
        else:
            await self.emit(run_id, "SYSTEM", "INFO", "RUN_STARTED", f"Run started for '{run.input_company_name}'")

        edge_cases: list[str] = _loads(run.detected_edge_cases_json, [])
        tokens, duration = run.total_tokens, run.total_duration_ms
        retry_count = run.audit_retry_count
        node = started_node
        current = None
        try:
            while node:
                current = node
                ctx = nodes.NodeContext(run_id, node, self.emit, self.services.llm, self.services.search,
                                        self.services.scraper, edge_cases=edge_cases)
                t0 = time.monotonic()
                cols, stop_status, again = await self._run_one(node, ctx, run, retry_count)
                dt = int((time.monotonic() - t0) * 1000)
                tokens += ctx.tokens
                duration += dt
                if again:  # N7 asked for one remediation pass through N6
                    retry_count += 1
                    cols.update(audit_retry_count=retry_count)
                    node_done = "N6"
                else:
                    node_done = node
                cols.update(last_completed_node=node_done, detected_edge_cases_json=json.dumps(edge_cases),
                            total_tokens=tokens, total_duration_ms=duration)
                if stop_status:
                    cols["status"] = stop_status
                await self._update(run_id, **cols)
                for k, v in cols.items():
                    setattr(run, k, v)
                if stop_status:
                    return
                if self.stop_after and node_done == self.stop_after:
                    return
                node = "N7" if again else _next_node(node_done)
            await self._update(run_id, status="COMPLETED")
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 — every failure becomes a retryable FAILED run
            reason = Redactor().text(f"{current}: {type(e).__name__}: {e}")[:1000]
            log.exception("run %s failed", run_id)
            await self._update(run_id, status="FAILED", error_reason=reason, total_tokens=tokens,
                               total_duration_ms=duration, detected_edge_cases_json=json.dumps(edge_cases))
            await self.emit(run_id, current or "SYSTEM", "HALT", "RUN_FAILED", f"Run failed at {current}: {reason}",
                            payload={"error_reason": reason, "retryable": True})

    async def _run_one(self, node: str, ctx: nodes.NodeContext, run: Run, retry_count: int):
        """Returns (columns_to_persist, terminal_status_or_None, remediation_requested)."""
        profile = InputProfile(**_loads(run.input_profile_json)) if run.input_profile_json else None
        if node == "N1":
            p = await nodes.run_node_1(ctx, run.input_company_name, run.input_description or "", run.input_outreach_intent)
            return {"input_profile_json": nodes.to_json(p)}, None, False
        if node == "N2":
            res = await nodes.run_node_2(ctx, profile)
            return {"raw_search_results_json": nodes.to_json(res)}, None, False
        if node == "N3":
            results = [SearchResult(**r) for r in _loads(run.raw_search_results_json, [])]
            out = await nodes.run_node_3(ctx, profile, results)
            cols = {"candidate_entities_json": json.dumps({"candidates": [c.model_dump() for c in out.candidates], "gate": out.gate}, default=str)}
            if out.resolved:
                cols["resolved_entity_json"] = nodes.to_json(out.resolved)
                cols["selected_candidate_id"] = out.resolved.candidate_id
            stop = None if out.route == "LOCKED" else out.route
            return cols, stop, False

        resolved = ScoredCandidate(**_loads(run.resolved_entity_json)) if run.resolved_entity_json else None
        if resolved is None:
            raise nodes.NodeFailure("No resolved entity available for signal mining")
        if node == "N4":
            results = [SearchResult(**r) for r in _loads(run.raw_search_results_json, [])]
            docs = await nodes.run_node_4(ctx, resolved, results)
            return {"raw_signals_json": nodes.to_json(docs)}, None, False
        if node == "N5":
            docs = [SourceDocument(**d) for d in _loads(run.raw_signals_json, [])]
            vs = await nodes.run_node_5(ctx, profile, resolved, docs)
            return {"verified_signals_json": json.dumps(vs, default=str)}, None, False
        vs = _loads(run.verified_signals_json)
        signals = [VerifiedSignal(**s) for s in vs["signals"]]
        if node == "N6":
            draft = await nodes.run_node_6(ctx, profile, resolved, signals, vs["primary_hook_id"], vs.get("secondary_hook_id"))
            return {"draft_candidate_json": nodes.to_json(draft)}, None, False
        if node == "N7":
            draft = OutreachDraftCandidate(**_loads(run.draft_candidate_json))
            result = await nodes.run_node_7(ctx, profile, resolved, signals, draft, vs["primary_hook_id"],
                                            vs.get("secondary_hook_id"), can_remediate=retry_count < MAX_AUDIT_RETRIES)
            if result.remediation:
                ctx6 = dataclasses.replace(ctx, node="N6", tokens=0)
                new_draft = await nodes.run_node_6(
                    ctx6, profile, resolved, signals, vs["primary_hook_id"], vs.get("secondary_hook_id"),
                    remediation=result.remediation, previous=draft,
                )
                ctx.tokens += ctx6.tokens
                return {"draft_candidate_json": nodes.to_json(new_draft)}, None, True
            return {"output_draft_json": nodes.to_json(result.output)}, "COMPLETED", False
        raise ValueError(node)

    # ------------------------------------------------------------------ HITL
    async def resolve(self, run_id: str, candidate_id: str) -> ScoredCandidate:
        run = await self._load(run_id)
        data = _loads(run.candidate_entities_json, {})
        cands = [ScoredCandidate(**c) for c in data.get("candidates", [])]
        chosen = next((c for c in cands if c.candidate_id == candidate_id), None)
        if chosen is None:
            raise LookupError(candidate_id)
        profile = InputProfile(**_loads(run.input_profile_json))
        edge_cases = _loads(run.detected_edge_cases_json, [])
        ctx = nodes.NodeContext(run_id, "N3", self.emit, None, None, None, edge_cases=edge_cases)
        await ctx.emit("DECISION", "HUMAN_DISAMBIGUATION_CONFIRMED",
                       f"Human selected {chosen.canonical_name} ({candidate_id}, score {chosen.s_total:.4f}); resuming at N4",
                       payload={"candidate_id": candidate_id, "canonical_name": chosen.canonical_name,
                                "rejected": [c.candidate_id for c in cands if c.candidate_id != candidate_id]})
        for c in cands:
            if c.candidate_id != candidate_id:
                await ctx.emit("DECISION", "HOMONYM_REJECTED", f"Rejected {c.canonical_name} ({c.s_total:.4f}) by human selection",
                               payload={"candidate_id": c.candidate_id, "reason": "human selection"})
        await nodes.finalize_lock(ctx, profile, chosen, "human")
        await ctx.emit("DECISION", "ENTITY_LOCKED", f"Locked {chosen.canonical_name} ({chosen.domain or 'no verified domain'}) by human selection",
                       metrics={"s_total": chosen.s_total}, payload=chosen.model_dump())
        await self._update(run_id, resolved_entity_json=nodes.to_json(chosen), selected_candidate_id=candidate_id,
                           status="QUEUED", detected_edge_cases_json=json.dumps(edge_cases))
        return chosen


_orch: Orchestrator | None = None


def get_orchestrator() -> Orchestrator:
    global _orch
    if _orch is None:
        _orch = Orchestrator()
    return _orch


def set_orchestrator(o: Orchestrator | None) -> None:
    global _orch
    _orch = o
