"""Administration: staff accounts and hospital settings (administrator only)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.models import User
from backend.services import accounts
from backend.services.auth import require_roles
from backend.services.database import get_db
from backend.services.hospital_state import NotFound, resolve_hospital

router = APIRouter(prefix="/admin", tags=["admin"])
Admin = Annotated[User, Depends(require_roles("admin"))]
DB = Annotated[Session, Depends(get_db)]


def _run(fn, *args):
    try:
        return fn(*args)
    except accounts.AccountError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


@router.get("/users")
def users(admin: Admin, db: DB) -> dict:
    return {"users": _run(accounts.list_users, db, admin),
            "roles": [{"id": r, "label": accounts.ROLE_LABELS[r]} for r in accounts.STAFF_ROLES]}


class NewUser(BaseModel):
    full_name: str = Field(min_length=1, max_length=160)
    email: str = Field(min_length=3, max_length=320)
    role: str


@router.post("/users")
def create_user(body: NewUser, admin: Admin, db: DB) -> dict:
    """Returns the temporary password once; the person must change it at first sign-in."""
    user, temp = _run(accounts.create_user, db, admin, body.full_name, body.email, body.role)
    return {"user": accounts.user_json(db, user), "temporary_password": temp}


@router.post("/users/{user_id}/reset-password")
def reset_password(user_id: int, admin: Admin, db: DB) -> dict:
    temp = _run(accounts.reset_password, db, admin, user_id)
    return {"temporary_password": temp}


class ActiveBody(BaseModel):
    active: bool


@router.post("/users/{user_id}/active")
def set_active(user_id: int, body: ActiveBody, admin: Admin, db: DB) -> dict:
    user = _run(accounts.set_active, db, admin, user_id, body.active)
    return {"user": accounts.user_json(db, user)}


@router.get("/hospital")
def hospital(admin: Admin, db: DB) -> dict:
    try:
        ctx = resolve_hospital(db, None)
    except NotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    return {"id": ctx.hospital.id, "name": ctx.hospital.name.split(" [")[0], "simulated": ctx.to_json().get("is_simulation", True)}


class HospitalBody(BaseModel):
    name: str = Field(min_length=3, max_length=120)


@router.put("/hospital")
def rename(body: HospitalBody, admin: Admin, db: DB) -> dict:
    try:
        ctx = resolve_hospital(db, None)
    except NotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    h = _run(accounts.rename_hospital, db, admin, ctx.hospital.id, body.name)
    return {"id": h.id, "name": h.name.split(" [")[0]}
