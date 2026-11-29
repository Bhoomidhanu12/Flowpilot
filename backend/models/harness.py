"""Agent harness traces: one row per agent run (see backend/harness/trace.py)."""

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.models.base import Base, utc_now


class AgentTrace(Base):
    __tablename__ = "agent_traces"

    id: Mapped[int] = mapped_column(primary_key=True)
    trace_id: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    parent_trace_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    agent: Mapped[str] = mapped_column(String(60), index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    scope: Mapped[str | None] = mapped_column(String(80), nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, index=True)
    latency_ms: Mapped[float] = mapped_column(Float, default=0)
    # ok | fallback | blocked | needs_approval | error
    status: Mapped[str] = mapped_column(String(20), index=True)
    # llm | llm_recording | rules | optimiser | none
    source: Mapped[str] = mapped_column(String(20), default="none")
    model: Mapped[str | None] = mapped_column(String(80), nullable=True)
    llm_calls: Mapped[int] = mapped_column(Integer, default=0)
    tool_calls: Mapped[int] = mapped_column(Integer, default=0)
    guard_events: Mapped[int] = mapped_column(Integer, default=0)
    input_summary: Mapped[str] = mapped_column(Text, default="")  # PII-masked, truncated
    output_summary: Mapped[str] = mapped_column(Text, default="")  # PII-masked, truncated
    steps: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
