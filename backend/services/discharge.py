"""Discharge workflow: forecast, sign order, complete steps, departure, chain timeline."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.agents.bed_agent import IST, as_utc
from backend.agents.discharge_agent import STEPS, InpatientContext, discharge_agent
from backend.agents.event_chain import chain_id, emit
from backend.agents.handover_agent import vitals_line
from backend.agents.scribe_agent import ScribeAgent, placeholders
from backend.harness.approval import ApprovalDenied, authorize
from backend.models import (
    Bed,
    ClinicalNote,
    DischargeChecklist,
    Encounter,
    Event,
    Hospital,
    MedicationOrder,
    Patient,
    Task,
    User,
    Vital,
    Ward,
)
from backend.services.audit import record_audit
from backend.services.hospital_state import HospitalContext

STEP_ROLES = {"summary": ("doctor",), "pharmacy": ("nurse", "admin"),
              "billing": ("bed_manager", "admin", "nurse"), "transport": ("nurse", "bed_manager", "admin")}
CHAIN_EVENTS = ("ipd.discharge_ordered", "discharge.checklist_started", "task.created", "task.completed",
                "discharge.summary_signed", "discharge.step_completed", "discharge.ready", "ipd.discharged",
                "bed.status_changed", "bed.available")


class DischargeError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def _guard_live(ctx: HospitalContext) -> None:
    if ctx.simulation_live:
        raise DischargeError(409, "A running simulation controls this hospital; wait for it to finish.")


def _authorize(action: str, user: User, encounter_id: int) -> None:
    try:
        authorize(action, user, entity=f"encounter:{encounter_id}")
    except ApprovalDenied as exc:
        raise DischargeError(403, str(exc)) from exc


def _age(dob: str | None, ctx: HospitalContext) -> int | None:
    if not dob:
        return None
    born, today = date.fromisoformat(dob), ctx.now.astimezone(IST).date()
    return today.year - born.year - ((today.month, today.day) < (born.month, born.day))


def _inpatients(db: Session, ctx: HospitalContext, ward_id: int | None = None):
    q = select(Encounter, Bed, Ward, Patient).join(Bed, Bed.id == Encounter.bed_id).join(
        Ward, Ward.id == Bed.ward_id).join(Patient, Patient.id == Encounter.patient_id).where(
        Encounter.hospital_id == ctx.hospital.id, Encounter.type == "ipd", Encounter.ended_at.is_(None))
    if ward_id:
        q = q.where(Ward.id == ward_id)
    return db.execute(q.order_by(Ward.id, Bed.id)).all()


def _checklists(db: Session, encounter_ids: list[int]) -> dict[int, DischargeChecklist]:
    out: dict[int, DischargeChecklist] = {}
    for c in db.scalars(select(DischargeChecklist).where(DischargeChecklist.encounter_id.in_(encounter_ids))
                        .order_by(DischargeChecklist.id)):
        if c.created_by_agent == discharge_agent.name or c.encounter_id not in out:
            out[c.encounter_id] = c  # prefer the agent's checklist
    return out


def forecast(db: Session, ctx: HospitalContext) -> dict[str, Any]:
    rows = _inpatients(db, ctx)
    patients = [InpatientContext(e.id, b.bed_number, w.id, w.name, w.ward_type, p.full_name,
                                 as_utc(e.started_at), e.status == "discharge_ordered") for e, b, w, p in rows]
    return {"hospital": ctx.to_json(), **discharge_agent.forecast_tomorrow(patients, ctx.now)}


def inpatients(db: Session, ctx: HospitalContext, ward_id: int | None) -> list[dict[str, Any]]:
    rows = _inpatients(db, ctx, ward_id)
    checklists = _checklists(db, [e.id for e, *_ in rows])
    out = []
    for e, b, w, p in rows:
        c = checklists.get(e.id)
        out.append({"encounter_id": e.id, "bed_number": b.bed_number, "ward": w.name, "ward_id": w.id,
                    "patient": {"name": p.full_name, "age": _age(p.date_of_birth, ctx), "sex": p.sex},
                    "admitted_at": as_utc(e.started_at).isoformat(),
                    "day": (ctx.now - as_utc(e.started_at)).days + 1, "status": e.status,
                    "discharge": discharge_agent.progress(c.items) if c and e.status == "discharge_ordered" else None})
    return out


def active(db: Session, ctx: HospitalContext) -> list[dict[str, Any]]:
    rows = [r for r in _inpatients(db, ctx) if r[0].status == "discharge_ordered"]
    checklists = _checklists(db, [e.id for e, *_ in rows])
    out = []
    for e, b, w, p in rows:
        c = checklists.get(e.id)
        if c is None:
            continue
        prog = discharge_agent.progress(c.items)
        out.append({"encounter_id": e.id, "bed_number": b.bed_number, "ward": w.name, "bed_status": b.status,
                    "patient": {"name": p.full_name, "age": _age(p.date_of_birth, ctx), "sex": p.sex},
                    "managed_by": "flowpilot" if c.created_by_agent == discharge_agent.name else "simulation",
                    "ready": c.status == "ready", "started_at": as_utc(c.created_at).isoformat(),
                    "expected_free_at": as_utc(b.expected_free_at).isoformat() if b.expected_free_at else None,
                    **prog})
    out.sort(key=lambda x: (x["managed_by"] != "flowpilot", -x["pct"]))
    return out


async def sign_order(db: Session, ctx: HospitalContext, encounter_id: int, user: User) -> None:
    _guard_live(ctx)
    _authorize("discharge.order", user, encounter_id)
    enc = db.get(Encounter, encounter_id)
    if enc is None or enc.hospital_id != ctx.hospital.id or enc.type != "ipd" or enc.ended_at is not None:
        raise DischargeError(404, "Inpatient encounter not found")
    if enc.status == "discharge_ordered":
        raise DischargeError(409, "Discharge already ordered")
    enc.status = "discharge_ordered"
    bed = db.get(Bed, enc.bed_id)
    record_audit(db, actor_type="human", actor_user_id=user.id, action="ipd.discharge_ordered",
                 entity_type="encounter", entity_id=enc.id, correlation_id=ctx.scope, details={"role": user.role})
    await emit(db, ctx, "ipd.discharge_ordered", "doctor", chain_id(enc.id), "api", encounter_id=enc.id,
               bed_id=bed.id if bed else None, ward_id=enc.ward_id, signed_by_user_id=user.id)
    db.expire_all()


def _checklist(db: Session, enc: Encounter) -> DischargeChecklist:
    c = db.scalar(select(DischargeChecklist).where(DischargeChecklist.encounter_id == enc.id,
                                                   DischargeChecklist.created_by_agent == discharge_agent.name))
    if c is None:
        raise DischargeError(409, "No FlowPilot discharge checklist for this patient")
    return c


def summary_draft(db: Session, ctx: HospitalContext, encounter_id: int, user: User) -> str:
    """Discharge summary filled from the record; unknowns stay as [blanks] for the doctor."""
    enc = db.get(Encounter, encounter_id)
    if enc is None:
        raise DischargeError(404, "Encounter not found")
    p = db.get(Patient, enc.patient_id)
    meds = list(db.scalars(select(MedicationOrder).where(MedicationOrder.encounter_id == enc.id,
                                                          MedicationOrder.status == "active")))
    last = db.scalar(select(Vital).where(Vital.encounter_id == enc.id).order_by(Vital.observed_at.desc()).limit(1))
    note = {"chief_complaints": [], "assessment": [], "advice": [], "follow_up": [],
            "examination": [{"text": f"Vitals at discharge: {vitals_line(last.measurements)}", "evidence": "vitals"}]
            if last else [],
            "medicines": [{"name": m.drug, "form": None, "dose": m.dose, "frequency": m.frequency,
                           "duration": None, "instructions": m.route} for m in meds]}
    h = db.get(Hospital, enc.hospital_id)
    today = ctx.now.astimezone(IST).date()
    return ScribeAgent().draft("discharge_summary", note, {
        "hospital": h.name.split(" [")[0], "patient": {"name": p.full_name, "age": _age(p.date_of_birth, ctx),
                                                       "sex": p.sex, "abha_id": p.abha_id},
        "doctor": user.full_name.removeprefix("Dr "), "registration_no": None, "date": f"{today:%d %b %Y}",
        "iso_date": today.isoformat(), "encounter_label": f"Inpatient encounter #{enc.id}",
        "admitted_on": f"{as_utc(enc.started_at).astimezone(IST):%d %b %Y}"})


async def complete_step(db: Session, ctx: HospitalContext, encounter_id: int, key: str, user: User,
                        text: str | None) -> None:
    _guard_live(ctx)
    if key not in STEP_ROLES:
        raise DischargeError(404, "Unknown step")
    _authorize("discharge.summary_sign" if key == "summary" else f"discharge.{key}", user, encounter_id)
    enc = db.get(Encounter, encounter_id)
    if enc is None or enc.hospital_id != ctx.hospital.id:
        raise DischargeError(404, "Encounter not found")
    checklist = _checklist(db, enc)
    item = next(i for i in checklist.items if i["key"] == key)
    if item["status"] == "done":
        raise DischargeError(409, "Step already done")
    chain = chain_id(enc.id)
    if key == "summary":
        if not text or placeholders(text):
            raise DischargeError(422, "Fill every [blank] in the discharge summary before signing")
        note = ClinicalNote(encounter_id=enc.id, author_user_id=user.id, note_type="discharge_summary",
                            content=text, source="discharge_agent_draft", approval_status="signed")
        db.add(note)
        db.flush()
        record_audit(db, actor_type="human", actor_user_id=user.id, action="discharge.summary_signed",
                     entity_type="encounter", entity_id=enc.id, correlation_id=ctx.scope,
                     details={"clinical_note_id": note.id})
        await emit(db, ctx, "discharge.summary_signed", "doctor", chain, "api", encounter_id=enc.id,
                   clinical_note_id=note.id)
    else:
        task = db.get(Task, item["task_id"]) if item.get("task_id") else None
        if task is not None:
            task.status = "done"
        record_audit(db, actor_type="human", actor_user_id=user.id, action=f"discharge.{key}_done",
                     entity_type="encounter", entity_id=enc.id, correlation_id=ctx.scope,
                     details={"task_id": item.get("task_id"), "role": user.role})
        await emit(db, ctx, "task.completed", "staff", chain, "api", task_id=item.get("task_id"), type=key,
                   encounter_id=enc.id, completed_by_user_id=user.id)
    db.expire_all()


async def depart(db: Session, ctx: HospitalContext, encounter_id: int, user: User) -> None:
    _guard_live(ctx)
    _authorize("discharge.depart", user, encounter_id)
    enc = db.get(Encounter, encounter_id)
    if enc is None or enc.hospital_id != ctx.hospital.id or enc.ended_at is not None:
        raise DischargeError(404, "Encounter not found")
    checklist = _checklist(db, enc)
    if checklist.status != "ready":
        left = [i["label"] for i in checklist.items if i["status"] != "done"]
        raise DischargeError(409, "Discharge steps still open: " + ", ".join(left))
    enc.status, enc.ended_at = "discharged", ctx.now
    checklist.status = "completed"
    record_audit(db, actor_type="human", actor_user_id=user.id, action="ipd.discharged", entity_type="encounter",
                 entity_id=enc.id, correlation_id=ctx.scope, details={"role": user.role})
    await emit(db, ctx, "ipd.discharged", "nurse", chain_id(enc.id), "api", encounter_id=enc.id,
               bed_id=enc.bed_id, ward_id=enc.ward_id)
    db.expire_all()


def chain_timeline(db: Session, ctx: HospitalContext, encounter_id: int) -> list[dict[str, Any]]:
    chain = chain_id(encounter_id)
    since = ctx.now - timedelta(days=3)
    events = db.scalars(select(Event).where(Event.correlation_id == ctx.scope, Event.event_type.in_(CHAIN_EVENTS),
                                            Event.published_at >= since).order_by(Event.id))
    return [{"id": e.id, "type": e.event_type, "at": as_utc(e.published_at).isoformat(), "source": e.source,
             "caused_by": e.payload.get("caused_by"),
             "detail": {k: v for k, v in e.payload.items()
                        if k in ("step", "done", "total", "type", "new", "old", "bed_number", "waiting_for_ward",
                                 "expected_ready_at")}}
            for e in events if e.payload.get("chain") == chain]


__all__ = ["STEPS"]
