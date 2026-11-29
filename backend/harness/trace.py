"""Tracer: every agent run is recorded with its steps, model, latency and outcome.

Usage::

    async with trace("scribe_agent", user_id=u.id, input=transcript) as t:
        ...                       # router, tools, guardrails and approvals add steps
        t.finish(output=note, source="llm")

Steps are added automatically by the other harness parts through a context
variable, so agent code does not pass the trace around. Text is PII-masked and
truncated before it is stored. Traces go to an in-memory ring buffer always,
and to the ``agent_traces`` table once ``configure_sink`` is called (the API
does this at startup).
"""

from __future__ import annotations

import json
import logging
import queue
import threading
import time
import uuid
from collections import deque
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session

from backend.harness.guardrails import mask_pii

log = logging.getLogger(__name__)
MAX_TEXT = 600
MAX_STEPS_STORED = 60
_current: ContextVar[Trace | None] = ContextVar("flowpilot_trace", default=None)
_sink: Callable[[], Session] | None = None
_writer: threading.Thread | None = None
_queue: queue.Queue[tuple[dict[str, Any], datetime]] = queue.Queue()
RECENT: deque[dict[str, Any]] = deque(maxlen=500)


def summarise(value: Any, limit: int = MAX_TEXT) -> str:
    if value is None:
        return ""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    text = mask_pii(text)
    return text if len(text) <= limit else text[: limit - 1] + "…"


@dataclass
class Trace:
    agent: str
    user_id: int | None = None
    scope: str | None = None
    input_summary: str = ""
    trace_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    parent_trace_id: str | None = None
    started_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    steps: list[dict[str, Any]] = field(default_factory=list)
    status: str = "ok"
    source: str = "none"
    model: str | None = None
    output_summary: str = ""
    error: str | None = None
    latency_ms: float = 0.0
    _t0: float = field(default_factory=time.perf_counter)

    # --- steps (called by router, tools, guardrails, approval) ---------
    def step(self, kind: str, **detail: Any) -> None:
        if len(self.steps) < MAX_STEPS_STORED:
            clean = {k: (summarise(v, 300) if isinstance(v, str) else v) for k, v in detail.items()}
            self.steps.append({"kind": kind, "t_ms": round((time.perf_counter() - self._t0) * 1000, 1), **clean})

    def count(self, kind: str) -> int:
        return sum(1 for s in self.steps if s["kind"] == kind)

    def finish(self, *, output: Any = None, source: str | None = None, status: str | None = None) -> None:
        if output is not None:
            self.output_summary = summarise(output)
        if source:
            self.source = source
        if status:
            self.status = status

    def to_json(self) -> dict[str, Any]:
        return {"trace_id": self.trace_id, "parent_trace_id": self.parent_trace_id, "agent": self.agent,
                "user_id": self.user_id, "scope": self.scope, "started_at": self.started_at.isoformat(),
                "latency_ms": self.latency_ms, "status": self.status, "source": self.source, "model": self.model,
                "llm_calls": self.count("llm_call"), "tool_calls": self.count("tool_call"),
                "guard_events": self.count("guard"), "input_summary": self.input_summary,
                "output_summary": self.output_summary, "steps": self.steps, "error": self.error}


def current() -> Trace | None:
    return _current.get()


def record(kind: str, **detail: Any) -> None:
    """Add a step to the active trace, if any (no-op outside a trace)."""
    t = _current.get()
    if t is not None:
        t.step(kind, **detail)


def configure_sink(session_factory: Callable[[], Session] | None) -> None:
    """Store traces in the DB via a background writer (None = memory only)."""
    global _sink, _writer
    flush()
    _sink = session_factory
    if session_factory is not None and (_writer is None or not _writer.is_alive()):
        _writer = threading.Thread(target=_write_loop, name="trace-writer", daemon=True)
        _writer.start()


def flush(timeout: float = 10.0) -> None:
    """Wait until queued traces are written (tests, shutdown)."""
    deadline = time.monotonic() + timeout
    while _sink is not None and _queue.unfinished_tasks and time.monotonic() < deadline:
        time.sleep(0.02)


def _persist(t: Trace) -> None:
    data = t.to_json()
    RECENT.appendleft(data)
    if _sink is None:
        return
    from backend.services.config import get_settings

    if get_settings().trace_enabled:
        _queue.put((data, t.started_at))


def _write_loop() -> None:
    """Writes traces outside the request. SQLite allows one writer, so the agent's own request may
    still hold the lock: retry with back-off instead of dropping the trace or blocking the agent."""
    from backend.models.harness import AgentTrace

    while True:
        data, started_at = _queue.get()
        try:
            for attempt in range(8):
                sink = _sink
                if sink is None:
                    break
                try:
                    with sink() as db:
                        db.add(AgentTrace(**{k: v for k, v in data.items() if k != "started_at"}, started_at=started_at))
                        db.commit()
                    break
                except Exception as exc:  # tracing must never break the agent
                    if attempt == 7:
                        log.warning("could not store trace %s: %s", data["trace_id"], exc)
                    time.sleep(0.25 * (attempt + 1))
        finally:
            _queue.task_done()


@contextmanager
def _open(agent: str, user_id: int | None, scope: str | None, input: Any) -> Iterator[Trace]:
    parent = _current.get()
    t = Trace(agent=agent, user_id=user_id if user_id is not None else (parent.user_id if parent else None),
              scope=scope or (parent.scope if parent else None), input_summary=summarise(input),
              parent_trace_id=parent.trace_id if parent else None)
    token = _current.set(t)
    try:
        yield t
    except Exception as exc:
        t.status, t.error = "error", summarise(f"{type(exc).__name__}: {exc}", 300)
        raise
    finally:
        _current.reset(token)
        t.latency_ms = round((time.perf_counter() - t._t0) * 1000, 1)
        if parent is not None:
            parent.step("sub_agent", agent=agent, trace_id=t.trace_id, status=t.status)
        _persist(t)


@asynccontextmanager
async def trace(agent: str, *, user_id: int | None = None, scope: str | None = None,
                input: Any = None) -> AsyncIterator[Trace]:
    with _open(agent, user_id, scope, input) as t:
        yield t


def trace_sync(agent: str, *, user_id: int | None = None, scope: str | None = None,
               input: Any = None) -> Any:
    """Synchronous variant for deterministic agents (planner, staffing, handover rules)."""
    return _open(agent, user_id, scope, input)
