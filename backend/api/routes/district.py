"""Command-centre overview (medical superintendent) and district view (CMHO)."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.models import User
from backend.services import command as command_svc
from backend.services import district as district_svc
from backend.services.audit import record_audit
from backend.services.auth import require_roles
from backend.services.database import get_db
from backend.services.hospital_state import NotFound, resolve_hospital

command_router = APIRouter(prefix="/command", tags=["command"])
district_router = APIRouter(prefix="/district", tags=["district"])
Manager = Annotated[User, Depends(require_roles("medical_superintendent", "admin", "bed_manager", "cmho"))]
Cmho = Annotated[User, Depends(require_roles("cmho", "admin", "medical_superintendent"))]
DB = Annotated[Session, Depends(get_db)]


def _ctx(db, hospital_id):
    try:
        return resolve_hospital(db, hospital_id)
    except NotFound as exc:
        raise HTTPException(404, str(exc)) from exc


@command_router.get("/overview")
def overview(_: Manager, db: DB, hospital_id: int | None = None) -> dict:
    """KPI cards, chart series and alerts for the medical superintendent."""
    return command_svc.overview(db, _ctx(db, hospital_id))


@district_router.get("/overview")
def district_overview(_: Cmho, db: DB, hospital_id: int | None = None) -> dict:
    return district_svc.overview(db, _ctx(db, hospital_id))


class AmbulanceBody(BaseModel):
    lat: float = Field(ge=22.0, le=23.5)
    lon: float = Field(ge=75.0, le=76.6)
    need: Literal["icu", "bed", "ed"] = "icu"


@district_router.post("/ambulance")
def ambulance(body: AmbulanceBody, user: Cmho, db: DB, hospital_id: int | None = None) -> dict:
    """Mock 108: nearest hospital with the needed free capacity, with ETA."""
    ctx = _ctx(db, hospital_id)
    result = district_svc.ambulance(db, ctx, body.lat, body.lon, body.need)
    record_audit(db, actor_type="human", actor_user_id=user.id, action="district.ambulance_mock",
                 entity_type="district", entity_id=None, correlation_id=ctx.scope,
                 details={"need": body.need, "recommended": (result["recommended"] or {}).get("facility_id"), "mock": True})
    db.commit()
    return result
