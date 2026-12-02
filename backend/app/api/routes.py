"""REST + gap-free SSE endpoints (SRS Phase 5, TDR C1-C6, D6, H3)."""
from __future__ import annotations

import asyncio
import hmac
import json
import time
from collections import defaultdict, deque
from typing import AsyncIterator, Callable, Optional

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sse_starlette.sse import EventSourceResponse

from app import database
from app.agent.orchestrator import OrchestratorBusy, get_orchestrator
from app.config import RATE_LIMIT_PER_MINUTE, SSE_HEARTBEAT_SECONDS, get_settings
from app.models import STREAM_END_STATUSES, Run, TelemetryEvent
from app.schemas import ResolveRequest, RunCreate
from app.telemetry import Redactor, bus, event_to_dict, get_emitter


class ApiError(Exception):
    def __init__(self, status: int, code: str, detail: str):
        self.status, self.code, self.detail = status, code, detail


def api_error_response(e: ApiError) -> JSONResponse:
    return JSONResponse({"detail": e.detail, "code": e.code}, status_code=e.status)


# ------------------------------------------------------------------ access control (H3)
def require_access(request: Request) -> None:
    token = get_settings().ACCESS_TOKEN
    if not token:
        return
    given = request.headers.get("x-access-token") or request.query_params.get("token") or ""
    if not hmac.compare_digest(given.encode(), token.encode()):
        raise ApiError(401, "UNAUTHORIZED", "Missing or invalid access token")


class RateLimiter:
    def __init__(self, per_minute: int):
        self.per_minute = per_minute
        self.hits: dict[str, deque] = defaultdict(deque)

    def check(self, key: str) -> None:
        now = time.monotonic()
        q = self.hits[key]
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= self.per_minute:
            raise ApiError(429, "RATE_LIMITED", f"More than {self.per_minute} runs per minute from this client")
        q.append(now)


rate_limiter = RateLimiter(RATE_LIMIT_PER_MINUTE)
router = APIRouter(prefix="/api", dependencies=[Depends(require_access)])


# ------------------------------------------------------------------ serialisation
def _j(s: Optional[str], default=None):
    return json.loads(s) if s else default


def run_summary(r: Run) -> dict:
    resolved = _j(r.resolved_entity_json)
    out = _j(r.output_draft_json)
    return {
        "id": r.id, "created_at": r.created_at, "updated_at": r.updated_at, "status": r.status,
        "last_completed_node": r.last_completed_node, "input_company_name": r.input_company_name,
        "canonical_name": resolved["canonical_name"] if resolved else None,
        "detected_edge_cases": _j(r.detected_edge_cases_json, []),
        "evidence_alignment_score": out["evidence_alignment_score"] if out else None,
        "error_reason": r.error_reason, "total_duration_ms": r.total_duration_ms, "total_tokens": r.total_tokens,
    }


def run_detail(r: Run, events: list[TelemetryEvent]) -> dict:
    cands = _j(r.candidate_entities_json, {})
    vs = _j(r.verified_signals_json, {})
    return {
        **run_summary(r),
        "input": {"company_name": r.input_company_name, "description": r.input_description or "",
                  "outreach_intent": r.input_outreach_intent},
        "input_profile": _j(r.input_profile_json),
        "candidates": cands.get("candidates", []), "gate": cands.get("gate"),
        "resolved_entity": _j(r.resolved_entity_json), "selected_candidate_id": r.selected_candidate_id,
        "verified_signals": vs.get("signals", []), "primary_hook_id": vs.get("primary_hook_id"),
        "secondary_hook_id": vs.get("secondary_hook_id"),
        "output": _j(r.output_draft_json), "audit_retry_count": r.audit_retry_count,
        "events": [event_to_dict(e) for e in events],
    }


async def _get_run(run_id: str) -> Run:
    async with database.session() as s:
        r = await s.get(Run, run_id)
    if r is None:
        raise ApiError(404, "RUN_NOT_FOUND", f"Run {run_id} not found")
    return r


# ------------------------------------------------------------------ REST
@router.post("/runs", status_code=201)
async def create_run(body: RunCreate, request: Request):
    orch = get_orchestrator()
    rate_limiter.check(request.client.host if request.client else "unknown")
    try:
        orch.ensure_capacity()
    except OrchestratorBusy as e:
        raise ApiError(429, "TOO_MANY_PENDING_RUNS", str(e)) from e
    async with database.session() as s:
        r = Run(input_company_name=body.company_name, input_description=body.description or "",
                input_outreach_intent=body.outreach_intent, status="QUEUED")
        s.add(r)
        await s.commit()
        rid = r.id
    await get_emitter().emit(rid, "SYSTEM", "INFO", "RUN_QUEUED", f"Run queued for '{body.company_name}'",
                             payload=body.model_dump())
    orch.submit(rid)
    return {"run_id": rid, "status": "QUEUED", "stream_url": f"/api/runs/{rid}/stream"}


@router.get("/runs")
async def list_runs(limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)):
    async with database.session() as s:
        rows = (await s.scalars(select(Run).order_by(Run.created_at.desc(), Run.id).limit(limit).offset(offset))).all()
        total = await s.scalar(select(func.count()).select_from(Run))
        counts = dict((await s.execute(select(Run.status, func.count()).group_by(Run.status))).all())
    return Redactor().deep({"items": [run_summary(r) for r in rows], "total": total, "counts": counts})


@router.get("/runs/{run_id}")
async def get_run(run_id: str):
    r = await _get_run(run_id)
    async with database.session() as s:
        evs = (await s.scalars(select(TelemetryEvent).where(TelemetryEvent.run_id == run_id)
                               .order_by(TelemetryEvent.sequence_num))).all()
    return Redactor().deep(run_detail(r, evs))  # TDR E6: responses are redacted too


@router.post("/runs/{run_id}/resolve", status_code=202)
async def resolve_run(run_id: str, body: ResolveRequest):
    r = await _get_run(run_id)
    if r.status != "AWAITING_DISAMBIGUATION":
        raise ApiError(409, "INVALID_STATE", f"Run is {r.status}; resolve requires AWAITING_DISAMBIGUATION")
    orch = get_orchestrator()
    try:
        orch.ensure_capacity()
        await orch.resolve(run_id, body.candidate_id)
    except OrchestratorBusy as e:
        raise ApiError(429, "TOO_MANY_PENDING_RUNS", str(e)) from e
    except LookupError as e:
        raise ApiError(422, "UNKNOWN_CANDIDATE", f"Candidate {body.candidate_id} is not one of this run's candidates") from e
    orch.submit(run_id)
    return {"run_id": run_id, "status": "QUEUED", "resume_at": "N4", "stream_url": f"/api/runs/{run_id}/stream"}


@router.post("/runs/{run_id}/retry", status_code=202)
async def retry_run(run_id: str):
    r = await _get_run(run_id)
    if r.status not in ("INTERRUPTED", "FAILED"):
        raise ApiError(409, "INVALID_STATE", f"Run is {r.status}; retry requires INTERRUPTED or FAILED")
    orch = get_orchestrator()
    try:
        orch.ensure_capacity()
    except OrchestratorBusy as e:
        raise ApiError(429, "TOO_MANY_PENDING_RUNS", str(e)) from e
    async with database.session() as s:
        row = await s.get(Run, run_id)
        row.status = "QUEUED"
        await s.commit()
    nxt = {None: "N1", "N1": "N2", "N2": "N3", "N3": "N4", "N4": "N5", "N5": "N6", "N6": "N7", "N7": "N7"}[r.last_completed_node]
    await get_emitter().emit(run_id, "SYSTEM", "INFO", "RUN_QUEUED",
                             f"Retry requested; will resume at {nxt} (last completed: {r.last_completed_node or 'none'})")
    orch.submit(run_id)
    return {"run_id": run_id, "status": "QUEUED", "resume_at": nxt, "stream_url": f"/api/runs/{run_id}/stream"}


# ------------------------------------------------------------------ SSE
async def _events_after(run_id: str, after: int) -> list[dict]:
    async with database.session() as s:
        evs = (await s.scalars(select(TelemetryEvent).where(TelemetryEvent.run_id == run_id, TelemetryEvent.sequence_num > after)
                               .order_by(TelemetryEvent.sequence_num))).all()
    return [event_to_dict(e) for e in evs]


async def _run_finished(run_id: str) -> bool:
    async with database.session() as s:
        status = await s.scalar(select(Run.status).where(Run.id == run_id))
    task = get_orchestrator().tasks.get(run_id)
    return status in STREAM_END_STATUSES and (task is None or task.done())


async def telemetry_stream(run_id: str, last_seen: int, is_disconnected: Callable[[], "asyncio.Future"] | None = None,
                           poll: float = 0.5) -> AsyncIterator[dict]:
    """SRS §3.2.3: subscribe -> replay persisted events > last_seen -> drain live queue, dropping any
    sequence_num <= max_sent. Yields sse-starlette dicts; ends with an `end` event once the run is
    terminal/paused and nothing is left to send."""
    max_sent = last_seen
    sub = bus.subscribe(run_id)
    try:
        while True:
            for ev in await _events_after(run_id, max_sent):  # catch-up (also after queue overflow)
                max_sent = ev["sequence_num"]
                yield {"id": str(ev["sequence_num"]), "event": "telemetry", "data": json.dumps(ev)}
            while True:
                if sub.overflowed:
                    sub = bus.subscribe(run_id)  # TDR D7: resubscribe, then re-read the gap from SQLite
                    break
                if is_disconnected and await is_disconnected():
                    return
                try:
                    ev = await asyncio.wait_for(sub.queue.get(), timeout=poll)
                except asyncio.TimeoutError:
                    if sub.queue.empty() and await _run_finished(run_id):
                        # final sweep: anything committed between the last read and now
                        for ev in await _events_after(run_id, max_sent):
                            max_sent = ev["sequence_num"]
                            yield {"id": str(ev["sequence_num"]), "event": "telemetry", "data": json.dumps(ev)}
                        async with database.session() as s:
                            status = await s.scalar(select(Run.status).where(Run.id == run_id))
                        yield {"event": "end", "data": json.dumps({"status": status, "last_sequence_num": max_sent})}
                        return
                    continue
                if ev["sequence_num"] <= max_sent:
                    continue  # already delivered by the catch-up query
                if ev["sequence_num"] > max_sent + 1:
                    # gap (event committed before we subscribed, published after) -> go back to SQLite
                    for gap in await _events_after(run_id, max_sent):
                        if gap["sequence_num"] >= ev["sequence_num"]:
                            break
                        max_sent = gap["sequence_num"]
                        yield {"id": str(gap["sequence_num"]), "event": "telemetry", "data": json.dumps(gap)}
                max_sent = ev["sequence_num"]
                yield {"id": str(ev["sequence_num"]), "event": "telemetry", "data": json.dumps(ev)}
    finally:
        bus.unsubscribe(run_id, sub)


@router.get("/runs/{run_id}/stream")
async def stream_run(run_id: str, request: Request, after_seq: Optional[int] = Query(None, ge=0)):
    await _get_run(run_id)
    header = request.headers.get("last-event-id")
    last_seen = 0
    if header and header.strip().isdigit():
        last_seen = int(header.strip())  # Last-Event-ID wins over ?after_seq (TDR C6)
    elif after_seq is not None:
        last_seen = after_seq
    return EventSourceResponse(telemetry_stream(run_id, last_seen, request.is_disconnected),
                               ping=int(SSE_HEARTBEAT_SECONDS), headers={"X-Accel-Buffering": "no"})
