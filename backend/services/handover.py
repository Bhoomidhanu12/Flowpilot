"""Nurse shift handover: gather ward care data, generate, confirm, acknowledge."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.agents.bed_agent import IST, as_utc
from backend.agents.discharge_agent import discharge_agent
from backend.agents.handover_agent import Dose, Lab, PatientCare, handover_agent
from backend.harness.approval import ApprovalDenied, authorize, submit_for_approval
from backend.harness.router import call_llm
from backend.harness.trace import trace
from backend.models import (
    Bed,
    ClinicalNote,
    DischargeChecklist,
    Encounter,
    Event,
    Handover,
    LabOrder,
    MedicationAdministration,
    MedicationOrder,
    Notification,
    NursingRiskAssessment,
    OpdRegistration,
    Patient,
    PatientPrecaution,
    User,
    Vital,
    Ward,
)
from backend.services.audit import record_audit
from backend.services.hospital_state import HospitalContext
from backend.services.planning_inputs import current_shift

NEXT_SHIFT = {"morning": "evening", "evening": "night", "night": "morning"}
SHIFT_END = {"morning": time(14), "evening": time(20), "night": time(8)}
COMPLAINTS = {"febrile_dengue_like": "fever (dengue season)", "labour_pregnancy": "pregnancy / labour",
              "poisoning_bite": "poisoning or bite", "neuro_seizure": "seizure / neurological symptoms",
              "minor": "a minor complaint"}


class HandoverError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def shift_info(now: datetime) -> dict[str, Any]:
    shift = current_shift(now)
    local = now.astimezone(IST)
    end_day = local.date() + (timedelta(days=1) if shift == "night" and local.time() >= time(20) else timedelta())
    end = datetime.combine(end_day, SHIFT_END[shift], tzinfo=IST)
    return {"shift": shift, "next_shift": NEXT_SHIFT[shift], "ends_at": end.isoformat(),
            "minutes_left": max(0, round((end - now).total_seconds() / 60))}


def _age(dob: str | None, now: datetime) -> int | None:
    if not dob:
        return None
    born, today = date.fromisoformat(dob), now.astimezone(IST).date()
    return today.year - born.year - ((today.month, today.day) < (born.month, born.day))


def _reasons(db: Session, ctx: HospitalContext, patient_ids: set[int]) -> dict[int, str]:
    out: dict[int, str] = {}
    since = ctx.now - timedelta(days=30)
    for ev in db.scalars(select(Event).where(Event.correlation_id == ctx.scope, Event.event_type == "ed.arrival",
                                             Event.published_at >= since).order_by(Event.id)):
        pid = ev.payload.get("patient_id")
        if pid in patient_ids and ev.payload.get("presenting_complaint"):
            c = ev.payload["presenting_complaint"]
            out[pid] = COMPLAINTS.get(c, c.replace("_", " ")) + " (via Emergency)"
    for reg in db.scalars(select(OpdRegistration).where(OpdRegistration.patient_id.in_(patient_ids))):
        out.setdefault(reg.patient_id, f"“{reg.symptoms}” (via OPD)")
    return out


def gather(db: Session, ctx: HospitalContext, ward: Ward) -> list[PatientCare]:
    now = ctx.now
    rows = db.execute(select(Encounter, Bed, Patient).join(Bed, Bed.id == Encounter.bed_id)
                      .join(Patient, Patient.id == Encounter.patient_id)
                      .where(Bed.ward_id == ward.id, Encounter.type == "ipd", Encounter.ended_at.is_(None))
                      .order_by(Bed.id)).all()
    ids = [e.id for e, _, _ in rows]
    since = now - timedelta(hours=36)
    vitals: dict[int, list] = {}
    for v in db.scalars(select(Vital).where(Vital.encounter_id.in_(ids), Vital.observed_at >= since,
                                            Vital.observed_at <= now)):
        vitals.setdefault(v.encounter_id, []).append((as_utc(v.observed_at), v.measurements))
    orders = {o.id: o for o in db.scalars(select(MedicationOrder).where(MedicationOrder.encounter_id.in_(ids),
                                                                        MedicationOrder.status == "active"))}
    doses: dict[int, list[Dose]] = {}
    for a in db.scalars(select(MedicationAdministration).where(
            MedicationAdministration.encounter_id.in_(ids),
            MedicationAdministration.scheduled_at >= now - timedelta(hours=24),
            MedicationAdministration.scheduled_at <= now)):
        o = orders.get(a.order_id)
        if o:
            doses.setdefault(a.encounter_id, []).append(Dose(o.drug, o.dose, o.route, o.frequency,
                                                             as_utc(a.scheduled_at), a.status))
    labs: dict[int, list[Lab]] = {}
    for lab in db.scalars(select(LabOrder).where(LabOrder.encounter_id.in_(ids))):
        labs.setdefault(lab.encounter_id, []).append(Lab(lab.test, lab.status, as_utc(lab.ordered_at),
                                                         lab.result_text, lab.abnormal, lab.acknowledged))
    notes: dict[int, list[str]] = {}
    for n in db.scalars(select(ClinicalNote).where(ClinicalNote.encounter_id.in_(ids),
                                                   ClinicalNote.note_type == "nursing")
                        .order_by(ClinicalNote.id.desc())):
        notes.setdefault(n.encounter_id, []).append(n.content)
    precautions = {pp.patient_id: pp.precaution for pp in db.scalars(select(PatientPrecaution).where(
        PatientPrecaution.patient_id.in_([p.id for _, _, p in rows]), PatientPrecaution.active.is_(True)))}
    checklists = {c.encounter_id: c for c in db.scalars(select(DischargeChecklist).where(
        DischargeChecklist.encounter_id.in_(ids)))}
    reasons = _reasons(db, ctx, {p.id for _, _, p in rows})
    risk = {}
    for ra in db.scalars(select(NursingRiskAssessment).where(NursingRiskAssessment.encounter_id.in_(ids))
                         .order_by(NursingRiskAssessment.assessed_at)):
        risk[ra.encounter_id] = ra  # latest wins
    care = []
    for e, b, p in rows:
        meds = sorted({f"{o.drug} {o.dose} {o.route} {o.frequency}" for o in orders.values() if o.encounter_id == e.id})
        c = checklists.get(e.id)
        prog = discharge_agent.progress(c.items) if c and e.status == "discharge_ordered" else None
        care.append(PatientCare(
            encounter_id=e.id, bed_number=b.bed_number, ward_name=ward.name, patient_name=p.full_name,
            age=_age(p.date_of_birth, now), sex=p.sex, admitted_at=as_utc(e.started_at), reason=reasons.get(p.id),
            vitals=vitals.get(e.id, []), active_medicines=meds, doses=doses.get(e.id, []), labs=labs.get(e.id, []),
            notes=notes.get(e.id, [])[:1], precaution=precautions.get(p.id),
            discharge={"done": prog["done"], "total": prog["total"]} if prog else None,
            morse_fall_score=risk[e.id].morse_fall_score if e.id in risk else None,
            braden_score=risk[e.id].braden_score if e.id in risk else None,
            risk_assessed=e.id in risk))
    return care


def serialize(db: Session, h: Handover) -> dict[str, Any]:
    names = {u.id: u.full_name for u in db.scalars(select(User).where(
        User.id.in_([x for x in (h.outgoing_user_id, h.incoming_user_id) if x])))}
    ward = db.get(Ward, h.ward_id)
    flagged = sum(1 for i in h.items if any(f["severity"] == "high" for f in i["flags"]))
    return {"id": h.id, "ward_id": h.ward_id, "ward": ward.name if ward else None, "status": h.status,
            "shift_from": h.shift_from, "shift_to": h.shift_to, "shift_end_at": as_utc(h.shift_end_at).isoformat(),
            "outgoing": {"id": h.outgoing_user_id, "name": names.get(h.outgoing_user_id)},
            "incoming": {"id": h.incoming_user_id, "name": names.get(h.incoming_user_id)} if h.incoming_user_id else None,
            "generated_at": as_utc(h.generated_at).isoformat(),
            "confirmed_at": as_utc(h.confirmed_at).isoformat() if h.confirmed_at else None,
            "acknowledged_at": as_utc(h.acknowledged_at).isoformat() if h.acknowledged_at else None,
            "patients": len(h.items), "patients_with_red_flags": flagged, "items": h.items}


async def generate(db: Session, ctx: HospitalContext, ward_id: int, user: User, llm=None) -> Handover:
    ward = db.get(Ward, ward_id)
    if ward is None or ward.hospital_id != ctx.hospital.id:
        raise HandoverError(404, "Ward not found")
    info = shift_info(ctx.now)
    end = datetime.fromisoformat(info["ends_at"]).astimezone(UTC)  # SQLite stores naive UTC
    cares = gather(db, ctx, ward)
    async with trace("handover_agent", user_id=user.id, scope=ctx.scope, input={"ward": ward.name, "patients": len(cares)}) as t:
        drafts = await _drafts(cares, ctx, llm)
        flagged = sum(any(f.severity == "high" for f in d.flags) for d in drafts)
        t.finish(output={"patients": len(drafts), "red_flag_patients": flagged},
                 source="llm" if any(d.source == "llm" for d in drafts) else "rules")
        submit_for_approval("handover.confirm", f"ward:{ward.id}", f"{len(drafts)} patients, {flagged} red flags")
    return await _store(db, ctx, ward_id, user, info, end, drafts)


async def _drafts(cares, ctx, llm):
    drafts = [handover_agent.patient(care, ctx.now) for care in cares]
    llm = llm or call_llm()
    if llm.enabled and drafts:  # optional rewrite with prompts.HANDOVER; template kept per patient otherwise
        drafts[0] = await handover_agent.polish(drafts[0], cares[0], llm)
        if drafts[0].source == "llm":  # only continue if the model is actually reachable
            gate = asyncio.Semaphore(4)

            async def one(h, care):
                async with gate:
                    return await handover_agent.polish(h, care, llm)
            drafts[1:] = await asyncio.gather(*(one(h, c) for h, c in zip(drafts[1:], cares[1:], strict=True)))
    return drafts


async def _store(db: Session, ctx: HospitalContext, ward_id: int, user: User, info: dict, end: datetime, drafts) -> Handover:
    items = [{**h.to_json(), "outgoing_note": "", "read": False} for h in drafts]
    sev = {"high": 0, "medium": 1, "info": 2}
    items.sort(key=lambda i: (min((sev[f["severity"]] for f in i["flags"]), default=3), -(i["news2"] or 0)))
    existing = db.scalar(select(Handover).where(Handover.ward_id == ward_id, Handover.status == "draft",
                                                Handover.outgoing_user_id == user.id))
    if existing:
        notes = {i["encounter_id"]: i.get("outgoing_note", "") for i in existing.items}
        for i in items:
            i["outgoing_note"] = notes.get(i["encounter_id"], "")
        existing.items, existing.generated_at, existing.shift_end_at = items, ctx.now, end
        h = existing
    else:
        h = Handover(hospital_id=ctx.hospital.id, ward_id=ward_id, shift_from=info["shift"], shift_to=info["next_shift"],
                     shift_end_at=end, status="draft", outgoing_user_id=user.id, generated_at=ctx.now, items=items)
        db.add(h)
    db.flush()
    record_audit(db, actor_type="agent", action="handover.generated", entity_type="handover", entity_id=h.id,
                 correlation_id=ctx.scope, details={"agent": handover_agent.name, "ward_id": ward_id,
                                                    "patients": len(items), "requested_by_user_id": user.id})
    db.commit()
    return h


def _authorize(action: str, user: User, handover_id: int) -> None:
    try:
        authorize(action, user, entity=f"handover:{handover_id}")
    except ApprovalDenied as exc:
        raise HandoverError(403, str(exc)) from exc


def _get(db: Session, handover_id: int) -> Handover:
    h = db.get(Handover, handover_id)
    if h is None:
        raise HandoverError(404, "Handover not found")
    return h


def save_notes(db: Session, handover_id: int, user: User, notes: dict[int, str]) -> Handover:
    h = _get(db, handover_id)
    _authorize("handover.confirm", user, handover_id)
    if h.status != "draft" or h.outgoing_user_id != user.id:
        raise HandoverError(409, "Only the outgoing nurse can edit a draft handover")
    h.items = [{**i, "outgoing_note": notes.get(i["encounter_id"], i.get("outgoing_note", ""))[:1000]}
               for i in h.items]
    db.commit()
    return h


def confirm(db: Session, ctx: HospitalContext, handover_id: int, user: User) -> Handover:
    h = _get(db, handover_id)
    if h.status != "draft" or h.outgoing_user_id != user.id:
        raise HandoverError(409, "Only the outgoing nurse can confirm this draft")
    h.status, h.confirmed_at = "confirmed", ctx.now
    db.add(Notification(hospital_id=h.hospital_id, recipient_role="nurse", ward_id=h.ward_id,
                        title="Handover ready to acknowledge",
                        body=f"{len(h.items)} patients; please review and acknowledge before taking over."))
    record_audit(db, actor_type="human", actor_user_id=user.id, action="handover.confirmed", entity_type="handover",
                 entity_id=h.id, correlation_id=ctx.scope, details={"patients": len(h.items)})
    db.commit()
    return h


def acknowledge(db: Session, ctx: HospitalContext, handover_id: int, user: User, read_ids: list[int]) -> Handover:
    h = _get(db, handover_id)
    _authorize("handover.acknowledge", user, handover_id)
    if h.status != "confirmed":
        raise HandoverError(409, "The outgoing nurse has not confirmed this handover yet")
    if h.outgoing_user_id == user.id:
        raise HandoverError(409, "The incoming nurse must be a different person from the outgoing nurse")
    read = set(read_ids)
    missing = [i["bed_number"] for i in h.items
               if any(f["severity"] == "high" for f in i["flags"]) and i["encounter_id"] not in read]
    if missing:
        raise HandoverError(422, "Review every red-flag patient before acknowledging: " + ", ".join(missing))
    h.items = [{**i, "read": i["encounter_id"] in read} for i in h.items]
    h.status, h.incoming_user_id, h.acknowledged_at = "acknowledged", user.id, ctx.now
    record_audit(db, actor_type="human", actor_user_id=user.id, action="handover.acknowledged", entity_type="handover",
                 entity_id=h.id, correlation_id=ctx.scope, details={"read": len(read), "patients": len(h.items)})
    db.commit()
    return h


def recent(db: Session, ward_id: int) -> list[Handover]:
    return list(db.scalars(select(Handover).where(Handover.ward_id == ward_id).order_by(Handover.id.desc()).limit(5)))
