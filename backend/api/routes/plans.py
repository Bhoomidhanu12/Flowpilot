"""Planning agent plans, approvals, notifications, and the copilot chat."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.agents.copilot import Copilot
from backend.models import Plan, PlanDetail, User
from backend.services import plans as plan_service
from backend.services.auth import require_roles
from backend.services.database import get_db
from backend.services.hospital_state import NotFound, resolve_hospital
from backend.services.planning_inputs import Scenario

MANAGER_ROLES = ("bed_manager", "medical_superintendent", "admin")
VIEW_ROLES = MANAGER_ROLES + ("nurse", "doctor", "cmho")

router = APIRouter(prefix="/plans", tags=["planning"])
copilot_router = APIRouter(prefix="/copilot", tags=["planning"])
notifications_router = APIRouter(prefix="/notifications", tags=["planning"])

Manager = Annotated[User, Depends(require_roles(*MANAGER_ROLES))]
Viewer = Annotated[User, Depends(require_roles(*VIEW_ROLES))]
DB = Annotated[Session, Depends(get_db)]
Language = Literal["en", "hi"]


def _ctx(db: Session, hospital_id: int | None):
    try:
        return resolve_hospital(db, hospital_id)
    except NotFound as exc:
        raise HTTPException(404, str(exc)) from exc


def _run(coro):
    async def wrapper():
        try:
            return await coro
        except plan_service.PlanError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
    return wrapper()


class ScenarioBody(BaseModel):
    waiting_patients: int | None = Field(default=None, ge=0, le=500)
    free_beds: int | None = Field(default=None, ge=0, le=500)
    doctors_unavailable: int | None = Field(default=None, ge=0, le=50)
    nurses_unavailable: int | None = Field(default=None, ge=0, le=100)


class ProposeBody(BaseModel):
    hospital_id: int | None = None
    scenario: ScenarioBody | None = None
    language: Language = "en"


@router.post("")
async def propose_plan(body: ProposeBody, user: Manager, db: DB) -> dict:
    """Run the planning agent: optimised assignments plus 2-3 scored alternatives."""
    ctx = _ctx(db, body.hospital_id)
    scenario = Scenario(**body.scenario.model_dump()) if body.scenario else None
    return await _run(plan_service.propose(db, ctx, scenario=scenario, user=user, language=body.language))


@router.get("")
def list_plans(_: Viewer, db: DB, hospital_id: int | None = None) -> list[dict]:
    return plan_service.list_plans(db, _ctx(db, hospital_id).hospital.id)


@router.get("/{plan_id}")
def get_plan(plan_id: int, _: Viewer, db: DB) -> dict:
    plan, detail = _load(db, plan_id)
    return plan_service.serialize(plan, detail)


@router.get("/{plan_id}/explanation")
async def get_explanation(plan_id: int, _: Viewer, db: DB, option: str = Query(...),
                          language: Language = "en") -> dict:
    """Plain-language explanation of one option (LLM, or templates as fallback)."""
    return await _run(plan_service.explanation(db, plan_id, option, language))


class AssignmentEdit(BaseModel):
    patient_key: str
    slot_key: str | None = None


class EditBody(BaseModel):
    option_id: str
    assignments: list[AssignmentEdit]


@router.post("/{plan_id}/edit")
async def edit_plan(plan_id: int, body: EditBody, user: Manager, db: DB) -> dict:
    """Change assignments; constraints are re-checked and scores recomputed by the optimiser."""
    return await _run(plan_service.edit(db, plan_id, body.option_id,
                                        [a.model_dump() for a in body.assignments], user))


class ApproveBody(BaseModel):
    option_id: str
    note: str | None = Field(default=None, max_length=1000)


@router.post("/{plan_id}/approve")
async def approve_plan(plan_id: int, body: ApproveBody, user: Manager, db: DB) -> dict:
    """Approve one option: creates tasks and notifications and writes the audit log."""
    return await _run(plan_service.approve(db, plan_id, body.option_id, user, body.note))


class RejectBody(BaseModel):
    reason: str | None = Field(default=None, max_length=1000)


@router.post("/{plan_id}/reject")
async def reject_plan(plan_id: int, body: RejectBody, user: Manager, db: DB) -> dict:
    return await _run(plan_service.reject(db, plan_id, user, body.reason))


@notifications_router.get("")
def get_notifications(user: Viewer, db: DB, hospital_id: int | None = None) -> list[dict]:
    return plan_service.list_notifications(db, _ctx(db, hospital_id).hospital.id, user.role)


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(max_length=4000)


class ChatBody(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    history: list[ChatMessage] = Field(default_factory=list, max_length=20)
    language: Language | None = None
    hospital_id: int | None = None


@copilot_router.post("/chat")
async def chat(body: ChatBody, user: Manager, db: DB) -> dict:
    """Ask in English or Hindi; the copilot uses tools and may propose a plan."""
    ctx = _ctx(db, body.hospital_id)
    reply = await _run(Copilot().chat(db, ctx, user, body.message,
                                      [m.model_dump() for m in body.history], body.language))
    return {"hospital": ctx.to_json(), **reply.to_json()}


def _load(db: Session, plan_id: int):
    plan, detail = db.get(Plan, plan_id), db.get(PlanDetail, plan_id)
    if plan is None or detail is None:
        raise HTTPException(404, f"Plan {plan_id} not found")
    return plan, detail
