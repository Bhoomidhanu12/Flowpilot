"""Staffing: roster, absences, replacement suggestions, approvals."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.models import User
from backend.services import staffing as svc
from backend.services.auth import require_roles
from backend.services.database import get_db
from backend.services.hospital_state import NotFound, resolve_hospital

router = APIRouter(prefix="/staffing", tags=["staffing"])
Viewer = Annotated[User, Depends(require_roles("nurse", "bed_manager", "medical_superintendent", "admin", "doctor"))]
Editor = Annotated[User, Depends(require_roles("nurse", "bed_manager", "medical_superintendent", "admin"))]
Approver = Annotated[User, Depends(require_roles("medical_superintendent", "admin"))]
DB = Annotated[Session, Depends(get_db)]


def _ctx(db: Session, hospital_id: int | None):
    try:
        return resolve_hospital(db, hospital_id)
    except NotFound as exc:
        raise HTTPException(404, str(exc)) from exc


def _run(fn, *args):
    try:
        return fn(*args)
    except svc.StaffingError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


@router.get("/roster")
def roster(_: Viewer, db: DB, shift: Literal["morning", "evening", "night"] | None = None,
           hospital_id: int | None = None) -> dict:
    """Roster by ward for a shift (default: the current shift on the hospital's clock)."""
    return svc.roster(db, _ctx(db, hospital_id), shift)


class AbsentBody(BaseModel):
    reason: str | None = Field(default=None, max_length=300)


@router.post("/shifts/{shift_id}/absent")
def mark_absent(shift_id: int, body: AbsentBody, user: Editor, db: DB, hospital_id: int | None = None) -> dict:
    """Mark absent; returns the staffing agent's replacement suggestions."""
    return _run(svc.mark_absent, db, _ctx(db, hospital_id), shift_id, user, body.reason)


@router.get("/shifts/{shift_id}/suggestions")
def suggestions(shift_id: int, _: Viewer, db: DB, hospital_id: int | None = None) -> dict:
    return _run(svc.suggestions, db, _ctx(db, hospital_id), shift_id)


class ApproveBody(BaseModel):
    staff_id: int


@router.post("/shifts/{shift_id}/approve")
def approve(shift_id: int, body: ApproveBody, user: Approver, db: DB, hospital_id: int | None = None) -> dict:
    """Medical superintendent approves a replacement: shifts updated, notifications sent, audit logged."""
    return _run(svc.approve, db, _ctx(db, hospital_id), shift_id, body.staff_id, user)
