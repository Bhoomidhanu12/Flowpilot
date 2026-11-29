"""The agent harness, made visible: eval pass rates, approval policy and traces."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.harness import approval
from backend.harness.trace import RECENT
from backend.models import AgentTrace, User
from backend.services.auth import get_current_user, require_roles
from backend.services.database import get_db

router = APIRouter(prefix="/harness", tags=["harness"])
DB = Annotated[Session, Depends(get_db)]
Staff = Annotated[User, Depends(get_current_user)]
Manager = Annotated[User, Depends(require_roles("medical_superintendent", "admin"))]
EVAL_RESULTS = Path(__file__).resolve().parents[3] / "evals" / "results" / "latest.json"


@router.get("/evals")
def evals(_: Staff) -> dict:
    """Latest `make evals` result (written to evals/results/latest.json)."""
    if not EVAL_RESULTS.exists():
        return {"results": None, "hint": "Run `make evals` to produce results."}
    return {"results": json.loads(EVAL_RESULTS.read_text())}


@router.get("/policy")
def policy(_: Staff) -> dict:
    return approval.describe()


def _row(t: AgentTrace, steps: bool = False) -> dict[str, Any]:
    d: dict[str, Any] = {"trace_id": t.trace_id, "parent_trace_id": t.parent_trace_id, "agent": t.agent, "user_id": t.user_id,
         "started_at": t.started_at.isoformat(), "latency_ms": t.latency_ms, "status": t.status, "source": t.source,
         "model": t.model, "llm_calls": t.llm_calls, "tool_calls": t.tool_calls, "guard_events": t.guard_events,
         "input_summary": t.input_summary, "output_summary": t.output_summary, "error": t.error}
    if steps:
        d["steps"] = t.steps
    return d


@router.get("/traces")
def traces(_: Manager, db: DB, agent: str | None = None, status: str | None = None, limit: int = 50) -> dict:
    q = select(AgentTrace).order_by(AgentTrace.id.desc()).limit(min(max(limit, 1), 200))
    if agent:
        q = q.where(AgentTrace.agent == agent)
    if status:
        q = q.where(AgentTrace.status == status)
    rows = [_row(t) for t in db.scalars(q)]
    stats = db.execute(select(AgentTrace.agent, AgentTrace.status, func.count(), func.avg(AgentTrace.latency_ms))
                       .group_by(AgentTrace.agent, AgentTrace.status)).all()
    summary: dict[str, dict] = {}
    for a, st, n, avg in stats:
        s = summary.setdefault(a, {"runs": 0, "by_status": {}, "avg_latency_ms": 0.0})
        s["avg_latency_ms"] = round((s["avg_latency_ms"] * s["runs"] + (avg or 0) * n) / (s["runs"] + n), 1)
        s["runs"] += n
        s["by_status"][st] = n
    if not rows and RECENT:  # sink not configured (scripts/tests): show the in-memory buffer
        rows = [{k: v for k, v in r.items() if k != "steps"} for r in list(RECENT)[:limit]]
    return {"traces": rows, "summary": summary}


@router.get("/traces/{trace_id}")
def trace_detail(trace_id: str, _: Manager, db: DB) -> dict:
    t = db.scalar(select(AgentTrace).where(AgentTrace.trace_id == trace_id))
    if t is None:
        mem = next((r for r in RECENT if r["trace_id"] == trace_id), None)
        if mem is None:
            raise HTTPException(404, "Trace not found")
        return mem
    children = [_row(c) for c in db.scalars(select(AgentTrace).where(AgentTrace.parent_trace_id == trace_id))]
    return {**_row(t, steps=True), "children": children}
