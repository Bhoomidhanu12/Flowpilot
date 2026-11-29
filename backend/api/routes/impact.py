"""Impact (before/after evaluation) and demo mode."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.models import User
from backend.services import demo as demo_svc
from backend.services import evaluation as eval_svc
from backend.services.audit import record_audit
from backend.services.auth import get_current_user, require_roles
from backend.services.config import get_settings
from backend.services.database import get_db
from backend.services.hospital_state import NotFound, resolve_hospital

impact_router = APIRouter(prefix="/impact", tags=["impact"])
demo_router = APIRouter(prefix="/demo", tags=["demo"])
DB = Annotated[Session, Depends(get_db)]
Staff = Annotated[User, Depends(get_current_user)]
Manager = Annotated[User, Depends(require_roles("medical_superintendent", "admin"))]


@impact_router.get("")
def latest(_: Staff, db: DB) -> dict:
    ev = eval_svc.latest(db)
    if ev is None:
        return {"evaluation": None}
    result = dict(ev.results)
    # Documentation time is measured live from signed scribe notes, so refresh it.
    doc = eval_svc.documentation_time(db)
    if doc["flowpilot"] is not None:
        doc["change_pct"] = round(100 * (doc["flowpilot"] - doc["baseline"]) / doc["baseline"], 1)
        doc["improved"] = doc["flowpilot"] < doc["baseline"]
    result["rows"] = [doc if r["key"] == "documentation" else r for r in result["rows"]]
    return {"evaluation": {"id": ev.id, "created_at": ev.created_at.isoformat(), **result}}


class RunBody(BaseModel):
    days: float = Field(default=7, ge=1, le=14)
    seed: int = Field(default=42, ge=0, le=10**6)
    dengue_surge: bool = False


@impact_router.post("/run")
def run(body: RunBody, user: Manager, db: DB) -> dict:
    """Re-run both 7-day simulations (about 20-30 s; runs in an in-memory database)."""
    result = eval_svc.run_evaluation(body.days, body.seed, body.dengue_surge, db)
    ev = eval_svc.save(db, result)
    record_audit(db, actor_type="human", actor_user_id=user.id, action="impact.evaluation_run",
                 entity_type="evaluation", entity_id=ev.id, details=body.model_dump())
    db.commit()
    return latest(user, db)


@demo_router.get("/scenes")
def scenes(_: Manager) -> dict:
    return {"enabled": get_settings().demo_mode_enabled and get_settings().environment.casefold() != "production",
            "scenes": demo_svc.SCENES, "total_seconds": sum(s["seconds"] for s in demo_svc.SCENES)}


@demo_router.post("/scenes/{key}")
async def run_scene(key: str, user: Manager, db: DB, hospital_id: int | None = None) -> dict:
    if get_settings().environment.casefold() == "production" or not get_settings().demo_mode_enabled:
        raise HTTPException(403, "Demo mode is turned off. An administrator can enable it with DEMO_MODE_ENABLED=true.")
    try:
        ctx = resolve_hospital(db, hospital_id)
        return await demo_svc.run_scene(db, ctx, key, user)
    except NotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    except demo_svc.DemoError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
