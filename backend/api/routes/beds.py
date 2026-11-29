"""Bed board, bed forecast, ED waiting list, bed status updates, live feed."""

from __future__ import annotations

import asyncio
import contextlib
from datetime import datetime
from typing import Annotated, Literal

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.agents.bed_agent import HORIZONS_HOURS, IST, as_utc, bed_agent
from backend.models import Bed, Encounter, Hospital, User, Ward
from backend.services.audit import emit_event, record_audit
from backend.services.auth import password_change_required, require_roles, token_via, user_from_token
from backend.services.database import get_db
from backend.services.hospital_state import (
    ALLOWED_TRANSITIONS,
    NotFound,
    bed_board,
    context_for,
    ed_waiting_list,
    forecast_inputs,
    list_hospitals,
    resolve_hospital,
)
from backend.services.live_feed import live_feed

VIEW_ROLES = ("doctor", "nurse", "bed_manager", "medical_superintendent", "cmho", "admin")
UPDATE_ROLES = ("nurse", "bed_manager", "medical_superintendent", "admin")

router = APIRouter(prefix="/beds", tags=["beds"])
hospitals_router = APIRouter(prefix="/hospitals", tags=["beds"])

Viewer = Annotated[User, Depends(require_roles(*VIEW_ROLES))]
Updater = Annotated[User, Depends(require_roles(*UPDATE_ROLES))]
DB = Annotated[Session, Depends(get_db)]
HospitalId = Annotated[int | None, Query(description="Defaults to the latest simulation")]


def _context(db: Session, hospital_id: int | None):
    try:
        return resolve_hospital(db, hospital_id)
    except NotFound as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc


@hospitals_router.get("")
def get_hospitals(_: Viewer, db: DB) -> list[dict]:
    """Hospitals the board can show (simulation runs are listed newest first)."""
    return list_hospitals(db)


@router.get("")
def get_beds(_: Viewer, db: DB, hospital_id: HospitalId = None) -> dict:
    """Every bed grouped by ward, with status, occupant, and allowed transitions."""
    return bed_board(db, _context(db, hospital_id))


@router.get("/forecast")
def get_bed_forecast(_: Viewer, db: DB, hospital_id: HospitalId = None) -> dict:
    """Beds likely to free in the next 2/4/8 hours, per bed and per ward."""
    ctx = _context(db, hospital_id)
    beds, history = forecast_inputs(db, ctx)
    result = bed_agent.forecast(beds, ctx.now, history)
    hospital_totals = {
        f"expected_{h}h": round(sum(f.probabilities[h] for f in result.beds), 1)
        for h in HORIZONS_HOURS
    }
    return {
        "hospital": ctx.to_json(),
        "as_of": ctx.now.isoformat(),
        "horizons_hours": list(HORIZONS_HOURS),
        "model": {
            "agent": bed_agent.name,
            **history.describe(),
            "note": "Forecast only. Bed assignment and discharge remain staff decisions.",
        },
        "totals": hospital_totals,
        "wards": result.ward_summary(),
        "beds": [f.to_json() for f in result.beds if f.confidence != "unlikely"],
    }


@router.get("/ed-waiting")
def get_ed_waiting(_: Viewer, db: DB, hospital_id: HospitalId = None) -> dict:
    """Patients in the ED with time waited and their nurse-assigned triage level."""
    return ed_waiting_list(db, _context(db, hospital_id))


class StatusUpdate(BaseModel):
    status: Literal["free", "occupied", "freeing", "cleaning", "reserved", "blocked"]
    expected_free_at: datetime | None = Field(
        default=None, description="Only for 'freeing': when staff expect the bed to be free")
    note: str | None = Field(default=None, max_length=500)


@router.post("/{bed_id}/status")
async def update_bed_status(bed_id: int, body: StatusUpdate, user: Updater, db: DB) -> dict:
    """Record a bed status change made by staff. The bed agent raises cleaning tasks."""
    bed = db.get(Bed, bed_id)
    if bed is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Bed {bed_id} not found")
    ward = db.get(Ward, bed.ward_id)
    ctx = context_for(db, db.get(Hospital, ward.hospital_id))
    if ctx.simulation_live:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "This hospital is being driven by a running simulation; manual changes would be "
            "overwritten. Wait for the run to finish or use a non-simulated hospital.",
        )
    old, new = bed.status, body.status
    if new not in ALLOWED_TRANSITIONS.get(old, set()):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"Cannot change bed {bed.bed_number} from '{old}' to '{new}'. "
            f"Allowed: {sorted(ALLOWED_TRANSITIONS.get(old, ()))}",
        )
    if body.expected_free_at is not None and new != "freeing":
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                            "expected_free_at is only valid with status 'freeing'")

    now = ctx.now  # the hospital's clock: simulated time for simulated hospitals
    ended_encounter = None
    if new == "cleaning" and old in ("occupied", "freeing"):
        # The patient has physically left the bed.
        enc = db.scalar(select(Encounter).where(
            Encounter.bed_id == bed.id, Encounter.type == "ipd", Encounter.ended_at.is_(None)))
        if enc is not None:
            enc.status, enc.ended_at = "discharged", now
            ended_encounter = enc.id
    if new in ("free", "cleaning", "blocked"):
        bed.current_patient_id = None
    bed.status = new
    bed.expected_free_at = as_utc(body.expected_free_at) if new == "freeing" else None

    record_audit(db, actor_type="human", actor_user_id=user.id, action="bed.status_changed",
                 entity_type="bed", entity_id=bed.id, correlation_id=ctx.scope,
                 details={"old": old, "new": new, "note": body.note, "role": user.role,
                          "ended_encounter_id": ended_encounter})
    tasks = bed_agent.on_status_changed(db, bed, hospital_id=ctx.hospital.id, old=old, new=new,
                                        now=now, correlation_id=ctx.scope)
    common = {"hospital_id": ctx.hospital.id}
    if ctx.sim_run is not None:
        common["sim_time"] = now.astimezone(IST).isoformat(timespec="seconds")
    await emit_event(db, event_type="bed.status_changed", source="api", correlation_id=ctx.scope,
                     published_at=now,
                     payload={**common, "bed_id": bed.id, "bed_number": bed.bed_number,
                              "ward": ward.name, "old": old, "new": new,
                              "changed_by_user_id": user.id,
                              "expected_free_at": _iso(bed.expected_free_at)})
    for task in tasks:
        event_type = "task.created" if task.status == "open" else "task.completed"
        await emit_event(db, event_type=event_type, source=bed_agent.name,
                         correlation_id=ctx.scope, published_at=now,
                         payload={**common, "task_id": task.id, "type": task.type,
                                  "bed_id": bed.id, "created_by": bed_agent.name})
    return {
        "bed": {"id": bed.id, "bed_number": bed.bed_number, "status": bed.status,
                "expected_free_at": _iso(bed.expected_free_at),
                "allowed_transitions": sorted(ALLOWED_TRANSITIONS.get(bed.status, ()))},
        "tasks": [{"id": t.id, "type": t.type, "status": t.status,
                   "description": t.description} for t in tasks],
    }


@router.websocket("/live")
async def beds_live(
    websocket: WebSocket,
    db: DB,
    token: str = Query(...),
    hospital_id: int | None = Query(default=None),
) -> None:
    """Stream bed, ED, discharge, and task events for one hospital.

    Browsers cannot set headers on a WebSocket, so the bearer token is passed
    as ``?token=``. Messages: ``hello``, ``events`` (a batch), ``resync``.
    """
    # Accept first so browsers see the close code (a pre-accept close is just
    # an HTTP 403, which looks the same as a network failure to the client).
    await websocket.accept()
    user = user_from_token(token, db)
    if user is not None and token_via(token) != "quick" and password_change_required(db, user):
        user = None  # temporary password not changed yet
    if user is None or user.role not in VIEW_ROLES:
        await websocket.close(code=4401 if user is None else 4403)
        return
    try:
        ctx = resolve_hospital(db, hospital_id)
    except NotFound:
        await websocket.close(code=4404)
        return
    scope, hello = ctx.scope, {"type": "hello", "hospital": ctx.to_json()}
    db.close()  # don't hold a connection for the socket's lifetime

    await websocket.send_json(hello)
    queue = live_feed.subscribe(scope)

    async def pump() -> None:
        while True:
            await websocket.send_json(await queue.get())

    sender = asyncio.create_task(pump())
    try:
        while True:  # clients may send pings; we only watch for disconnect
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        sender.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await sender
        live_feed.unsubscribe(scope, queue)


def _iso(dt: datetime | None) -> str | None:
    dt = as_utc(dt)
    return dt.isoformat() if dt else None
