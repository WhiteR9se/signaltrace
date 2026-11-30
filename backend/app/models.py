"""ORM models (SRS §6.1 + TDR B1 checkpoint columns)."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


RUN_STATUSES = (
    "QUEUED",
    "RUNNING",
    "AWAITING_DISAMBIGUATION",
    "COMPLETED",
    "UNVERIFIABLE_ENTITY",
    "INTERRUPTED",
    "FAILED",
)
TERMINAL_STATUSES = {"COMPLETED", "UNVERIFIABLE_ENTITY"}
STREAM_END_STATUSES = {"COMPLETED", "UNVERIFIABLE_ENTITY", "FAILED", "INTERRUPTED", "AWAITING_DISAMBIGUATION"}
LEVELS = ("INFO", "TOOL", "LLM", "DECISION", "VERIFY", "SECURITY", "HALT")


class Run(Base):
    __tablename__ = "runs"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    created_at: Mapped[str] = mapped_column(String, default=utcnow_iso)
    updated_at: Mapped[str] = mapped_column(String, default=utcnow_iso, onupdate=utcnow_iso)
    status: Mapped[str] = mapped_column(String, default="QUEUED", index=True)
    last_completed_node: Mapped[str | None] = mapped_column(String, nullable=True)
    input_company_name: Mapped[str] = mapped_column(Text, nullable=False)
    input_description: Mapped[str | None] = mapped_column(Text, nullable=True)
    input_outreach_intent: Mapped[str] = mapped_column(Text, nullable=False)
    detected_edge_cases_json: Mapped[str] = mapped_column(Text, default="[]")
    input_profile_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    raw_search_results_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    candidate_entities_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolved_entity_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    selected_candidate_id: Mapped[str | None] = mapped_column(String, nullable=True)
    raw_signals_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    verified_signals_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    draft_candidate_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    output_draft_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    audit_retry_count: Mapped[int] = mapped_column(Integer, default=0)
    error_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    total_duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    total_tokens: Mapped[int] = mapped_column(Integer, default=0)

    events: Mapped[list["TelemetryEvent"]] = relationship(
        back_populates="run", cascade="all, delete-orphan", passive_deletes=True
    )


class TelemetryEvent(Base):
    __tablename__ = "telemetry_events"
    __table_args__ = (UniqueConstraint("run_id", "sequence_num", name="uq_run_seq"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"), index=True)
    sequence_num: Mapped[int] = mapped_column(Integer, nullable=False)
    timestamp: Mapped[str] = mapped_column(String, default=utcnow_iso)
    elapsed_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    node: Mapped[str] = mapped_column(String, nullable=False)
    level: Mapped[str] = mapped_column(String, nullable=False)
    event_type: Mapped[str] = mapped_column(String, nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    metrics_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    payload_json: Mapped[str | None] = mapped_column(Text, nullable=True)

    run: Mapped[Run] = relationship(back_populates="events")
