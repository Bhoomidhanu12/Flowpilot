"""Discharge workflow and nurse handover APIs."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models import User, Ward
from backend.services import discharge as dsvc
from backend.services import handover as hsvc
from backend.services.auth import require_roles
from backend.services.database import get_db
from backend.services.hospital_state import NotFound, resolve_hospital

discharge_router = APIRouter(prefix="/discharge", tags=["discharge"])
handover_router = APIRouter(prefix="/handover", tags=["handover"])
WardStaff = Annotated[User, Depends(require_roles("doctor", "nurse", "bed_manager", "medical_superintendent", "admin"))]
Doctor = Annotated[User, Depends(require_roles("doctor"))]
NurseOrBedManager = Annotated[User, Depends(require_roles("nurse", "bed_manager", "admin"))]
Nurse = Annotated[User, Depends(require_roles("nurse", "admin"))]
DB = Annotated[Session, Depends(get_db)]


def _ctx(db: Session, hospital_id: int | None):
    try:
        return resolve_hospital(db, hospital_id)
    except NotFound as exc:
        raise HTTPException(404, str(exc)) from exc


async def _guard(coro):
    try:
        return await coro
    except dsvc.DischargeError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


def _h(fn, *args):
    try:
        return fn(*args)
    except hsvc.HandoverError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


# ------------------------------------------------------------------ discharge
@discharge_router.get("/forecast")
def discharge_forecast(_: WardStaff, db: DB, hospital_id: int | None = None) -> dict:
    """Tomorrow's likely discharges per ward (planning aid)."""
    return dsvc.forecast(db, _ctx(db, hospital_id))


@discharge_router.get("/inpatients")
def list_inpatients(_: WardStaff, db: DB, ward_id: int | None = None, hospital_id: int | None = None) -> list[dict]:
    return dsvc.inpatients(db, _ctx(db, hospital_id), ward_id)


@discharge_router.get("/active")
def active_discharges(_: WardStaff, db: DB, hospital_id: int | None = None) -> list[dict]:
    """Discharges in progress, with a progress bar per patient."""
    return dsvc.active(db, _ctx(db, hospital_id))


@discharge_router.post("/{encounter_id}/order")
async def sign_order(encounter_id: int, user: Doctor, db: DB, hospital_id: int | None = None) -> dict:
    """The doctor signs the discharge order; the event chain starts the parallel checklist."""
    ctx = _ctx(db, hospital_id)
    await _guard(dsvc.sign_order(db, ctx, encounter_id, user))
    return {"encounter_id": encounter_id, "chain": dsvc.chain_timeline(db, ctx, encounter_id),
            "discharge": next((d for d in dsvc.active(db, ctx) if d["encounter_id"] == encounter_id), None)}


@discharge_router.get("/{encounter_id}/summary-draft")
def summary_draft(encounter_id: int, user: Doctor, db: DB, hospital_id: int | None = None) -> dict:
    try:
        return {"text": dsvc.summary_draft(db, _ctx(db, hospital_id), encounter_id, user)}
    except dsvc.DischargeError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


class StepBody(BaseModel):
    text: str | None = Field(default=None, max_length=20000)


@discharge_router.post("/{encounter_id}/steps/{key}")
async def complete_step(encounter_id: int, key: str, body: StepBody, user: WardStaff, db: DB,
                        hospital_id: int | None = None) -> dict:
    ctx = _ctx(db, hospital_id)
    await _guard(dsvc.complete_step(db, ctx, encounter_id, key, user, body.text))
    return {"discharge": next((d for d in dsvc.active(db, ctx) if d["encounter_id"] == encounter_id), None),
            "chain": dsvc.chain_timeline(db, ctx, encounter_id)}


@discharge_router.post("/{encounter_id}/depart")
async def depart(encounter_id: int, user: NurseOrBedManager, db: DB, hospital_id: int | None = None) -> dict:
    """Record that the patient has left; the bed agent raises the cleaning task."""
    ctx = _ctx(db, hospital_id)
    await _guard(dsvc.depart(db, ctx, encounter_id, user))
    return {"chain": dsvc.chain_timeline(db, ctx, encounter_id)}


@discharge_router.get("/{encounter_id}/chain")
def chain(encounter_id: int, _: WardStaff, db: DB, hospital_id: int | None = None) -> list[dict]:
    return dsvc.chain_timeline(db, _ctx(db, hospital_id), encounter_id)


# ------------------------------------------------------------------- handover
@handover_router.get("/wards")
def wards(_: Nurse, db: DB, hospital_id: int | None = None) -> dict:
    ctx = _ctx(db, hospital_id)
    return {"hospital": ctx.to_json(), "shift": hsvc.shift_info(ctx.now),
            "wards": [{"id": w.id, "name": w.name} for w in db.scalars(
                select(Ward).where(Ward.hospital_id == ctx.hospital.id).order_by(Ward.id))]}


class GenerateBody(BaseModel):
    ward_id: int


@handover_router.post("")
async def generate(body: GenerateBody, user: Nurse, db: DB, hospital_id: int | None = None) -> dict:
    """Outgoing nurse: generate (or refresh) the SBAR handover for a ward."""
    ctx = _ctx(db, hospital_id)
    try:
        h = await hsvc.generate(db, ctx, body.ward_id, user)
    except hsvc.HandoverError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    return hsvc.serialize(db, h)


@handover_router.get("")
def list_handovers(ward_id: int, _: Nurse, db: DB) -> list[dict]:
    return [hsvc.serialize(db, h) for h in hsvc.recent(db, ward_id)]


class NotesBody(BaseModel):
    notes: dict[int, str]


@handover_router.put("/{handover_id}")
def save_notes(handover_id: int, body: NotesBody, user: Nurse, db: DB) -> dict:
    return hsvc.serialize(db, _h(hsvc.save_notes, db, handover_id, user, body.notes))


@handover_router.post("/{handover_id}/confirm")
def confirm(handover_id: int, user: Nurse, db: DB, hospital_id: int | None = None) -> dict:
    return hsvc.serialize(db, _h(hsvc.confirm, db, _ctx(db, hospital_id), handover_id, user))


class AckBody(BaseModel):
    read_encounter_ids: list[int] = Field(default_factory=list)


@handover_router.post("/{handover_id}/acknowledge")
def acknowledge(handover_id: int, body: AckBody, user: Nurse, db: DB, hospital_id: int | None = None) -> dict:
    """Incoming nurse (a different person) acknowledges; red-flag patients must be reviewed."""
    return hsvc.serialize(db, _h(hsvc.acknowledge, db, _ctx(db, hospital_id), handover_id, user,
                                 body.read_encounter_ids))
