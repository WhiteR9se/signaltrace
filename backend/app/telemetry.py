"""Secret-redacting TelemetryEmitter + in-process SSE pub/sub bus (SRS §3.2, Phase 1 task 3)."""
from __future__ import annotations

import asyncio
import json
import re
from collections import defaultdict
from datetime import datetime
from typing import Any

from sqlalchemy import func, select

from app import database
from app.config import SUBSCRIBER_QUEUE_SIZE, get_settings
from app.models import LEVELS, Run, TelemetryEvent, utcnow_iso

REDACTED = "[REDACTED_SECRET]"
_GENERIC_PATTERNS = [
    re.compile(r"Bearer\s+[A-Za-z0-9._~+/\-]+=*", re.IGNORECASE),
    re.compile(r"AIza[0-9A-Za-z\-_]{35}"),
    re.compile(r"tvly-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"(?<=://)[^/\s:@]+:[^/\s@]+(?=@)"),  # user:password@ inside any connection URL
]


class Redactor:
    """Masks configured API key values, Bearer tokens and known key shapes (TDR E6)."""

    def __init__(self, secrets: list[str] | None = None):
        if secrets is None:
            s = get_settings()
            from urllib.parse import urlsplit

            try:  # a Postgres URL carries a password (Neon); never let it reach telemetry
                db_password = urlsplit(s.DATABASE_URL).password
            except ValueError:
                db_password = None
            secrets = [s.GEMINI_API_KEY, s.TAVILY_API_KEY, s.ACCESS_TOKEN, db_password]
        # Guard: an empty or very short secret would redact everything.
        self._literals = sorted({x for x in secrets if x and len(x) >= 8}, key=len, reverse=True)

    def text(self, value: str) -> str:
        for lit in self._literals:
            value = value.replace(lit, REDACTED)
        for pat in _GENERIC_PATTERNS:
            value = pat.sub(REDACTED, value)
        return value

    def deep(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, dict):
            return {self.deep(k) if isinstance(k, str) else k: self.deep(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.deep(v) for v in value]
        return value


class Subscriber:
    def __init__(self) -> None:
        self.queue: asyncio.Queue[dict] = asyncio.Queue(maxsize=SUBSCRIBER_QUEUE_SIZE)
        self.overflowed = False


class TelemetryBus:
    def __init__(self) -> None:
        self._subs: dict[str, set[Subscriber]] = defaultdict(set)

    def subscribe(self, run_id: str) -> Subscriber:
        sub = Subscriber()
        self._subs[run_id].add(sub)
        return sub

    def unsubscribe(self, run_id: str, sub: Subscriber) -> None:
        self._subs.get(run_id, set()).discard(sub)
        if run_id in self._subs and not self._subs[run_id]:
            del self._subs[run_id]

    def publish(self, run_id: str, event: dict) -> None:
        for sub in list(self._subs.get(run_id, ())):
            try:
                sub.queue.put_nowait(event)
            except asyncio.QueueFull:
                # TDR D7: drop the slow subscriber; its stream loop re-reads from SQLite.
                sub.overflowed = True
                self.unsubscribe(run_id, sub)

    def subscriber_count(self, run_id: str) -> int:
        return len(self._subs.get(run_id, ()))


def event_to_dict(ev: TelemetryEvent) -> dict:
    return {
        "run_id": ev.run_id,
        "sequence_num": ev.sequence_num,
        "timestamp": ev.timestamp,
        "elapsed_ms": ev.elapsed_ms,
        "node": ev.node,
        "level": ev.level,
        "event_type": ev.event_type,
        "summary": ev.summary,
        "metrics": json.loads(ev.metrics_json) if ev.metrics_json else None,
        "payload": json.loads(ev.payload_json) if ev.payload_json else None,
    }


def _parse_iso(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


class TelemetryEmitter:
    def __init__(self, bus: TelemetryBus, redactor: Redactor | None = None) -> None:
        self.bus = bus
        self.redactor = redactor or Redactor()
        self._locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def emit(
        self,
        run_id: str,
        node: str,
        level: str,
        event_type: str,
        summary: str,
        metrics: dict | None = None,
        payload: Any = None,
    ) -> dict:
        if level not in LEVELS:
            raise ValueError(f"unknown telemetry level {level}")
        r = self.redactor
        summary = r.text(summary)
        metrics = r.deep(metrics) if metrics is not None else None
        payload = r.deep(payload) if payload is not None else None

        async with self._locks[run_id]:  # TDR D8: one writer per run at a time
            async with database.session() as s:
                run = await s.get(Run, run_id)
                if run is None:
                    raise KeyError(run_id)
                max_seq = await s.scalar(
                    select(func.coalesce(func.max(TelemetryEvent.sequence_num), 0)).where(
                        TelemetryEvent.run_id == run_id
                    )
                )
                now = utcnow_iso()
                elapsed = int((_parse_iso(now) - _parse_iso(run.created_at)).total_seconds() * 1000)
                ev = TelemetryEvent(
                    run_id=run_id,
                    sequence_num=int(max_seq) + 1,
                    timestamp=now,
                    elapsed_ms=max(0, elapsed),
                    node=node,
                    level=level,
                    event_type=event_type,
                    summary=summary,
                    metrics_json=json.dumps(metrics, default=str) if metrics is not None else None,
                    payload_json=json.dumps(payload, default=str) if payload is not None else None,
                )
                s.add(ev)
                await s.commit()
                data = event_to_dict(ev)
        self.bus.publish(run_id, data)
        return data


bus = TelemetryBus()
emitter: TelemetryEmitter | None = None


def get_emitter() -> TelemetryEmitter:
    global emitter
    if emitter is None:
        emitter = TelemetryEmitter(bus)
    return emitter
