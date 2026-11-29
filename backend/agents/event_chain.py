"""The discharge-to-next-patient event chain, as agents subscribed to the event bus.

    ipd.discharge_ordered   (doctor signs)
      -> discharge agent: checklist + parallel tasks (pharmacy, billing/PM-JAY, transport),
         summary draft requested, bed -> "freeing" with an expected free time
    task.completed / discharge.summary_signed   (staff finish a step)
      -> discharge agent: tick the step; when all four are done -> discharge.ready
    ipd.discharged          (nurse records the patient left)
      -> bed agent: bed -> cleaning, cleaning task raised
    bed.status_changed -> free   (housekeeping / nurse marks it clean)
      -> planning hook: tell the bed manager how many patients are waiting for that ward
         (any assignment still goes through the planning agent and human approval)

Only events emitted through ``emit_event`` (API actions) travel the bus; the
simulator runs its own internal version of this chain. Each handler opens its
own session and never raises into the request that published the event.
Every event it emits carries ``chain`` (``encounter-<id>``) and ``caused_by``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.agents.bed_agent import IST, as_utc, bed_agent
from backend.agents.discharge_agent import STEPS, discharge_agent
from backend.models import (
    Bed,
    BedRequest,
    DischargeChecklist,
    Encounter,
    Hospital,
    Notification,
    Patient,
    Task,
    Ward,
    WardRule,
)
from backend.services.audit import emit_event, record_audit
from backend.services.event_bus import DomainEvent, EventBus
from backend.services.hospital_state import HospitalContext, context_for

log = logging.getLogger(__name__)
CLEANING_MINUTES = 40
_session_factory: Callable[[], Session] | None = None


def configure(session_factory: Callable[[], Session] | None) -> None:
    global _session_factory
    _session_factory = session_factory


def _sessions() -> Callable[[], Session]:
    if _session_factory is None:
        from backend.services.database import SessionLocal

        return SessionLocal
    return _session_factory


def _subscriptions():
    return (("ipd.discharge_ordered", on_discharge_ordered), ("task.completed", on_task_completed),
            ("discharge.summary_signed", on_summary_signed), ("ipd.discharged", on_discharged),
            ("bed.status_changed", on_bed_status_changed))


async def install(bus: EventBus, session_factory: Callable[[], Session] | None = None) -> None:
    if session_factory is not None:
        configure(session_factory)
    for event_type, handler in _subscriptions():
        await bus.subscribe(event_type, _safe(handler))


async def uninstall(bus: EventBus) -> None:
    for event_type, handler in _subscriptions():
        await bus.unsubscribe(event_type, _safe(handler))
    configure(None)


_wrapped: dict[Callable, Callable] = {}


def _safe(handler):
    if handler in _wrapped:
        return _wrapped[handler]

    async def run(event: DomainEvent) -> None:
        try:
            await handler(event)
        except Exception:
            log.exception("event-chain handler %s failed for %s", handler.__name__, event.event_type)

    run.__name__ = handler.__name__
    _wrapped[handler] = run
    return run


def chain_id(encounter_id: int) -> str:
    return f"encounter-{encounter_id}"


async def emit(db: Session, ctx: HospitalContext, event_type: str, caused_by: str, chain: str | None,
               source: str, **payload: Any) -> None:
    body = {"hospital_id": ctx.hospital.id, "chain": chain, "caused_by": caused_by, **payload}
    if ctx.sim_run is not None:
        body["sim_time"] = ctx.now.astimezone(IST).isoformat(timespec="seconds")
    await emit_event(db, event_type=event_type, payload=body, source=source,
                     correlation_id=ctx.scope, published_at=ctx.now)


def _ctx(db: Session, hospital_id: int) -> HospitalContext:
    return context_for(db, db.get(Hospital, hospital_id))


def _notify(db: Session, hospital_id: int, role: str, title: str, body: str, ward_id: int | None = None) -> None:
    db.add(Notification(hospital_id=hospital_id, recipient_role=role, ward_id=ward_id, title=title, body=body))


# --------------------------------------------------------------- handlers
async def on_discharge_ordered(event: DomainEvent) -> None:
    p = event.payload
    with _sessions()() as db:
        enc = db.get(Encounter, p["encounter_id"])
        if enc is None or enc.bed_id is None:
            return
        if db.scalar(select(DischargeChecklist).where(DischargeChecklist.encounter_id == enc.id,
                                                       DischargeChecklist.created_by_agent == discharge_agent.name)):
            return  # already running
        ctx = _ctx(db, enc.hospital_id)
        bed, ward = db.get(Bed, enc.bed_id), db.get(Ward, enc.ward_id)
        patient = db.get(Patient, enc.patient_id)
        items = discharge_agent.checklist(patient_id=patient.id, abha_id=patient.abha_id,
                                          ward_type=ward.ward_type, now=ctx.now)
        tasks = []
        for step, item in zip(STEPS, items):
            if step["task_type"] is None:
                continue
            task = Task(hospital_id=enc.hospital_id, encounter_id=enc.id, bed_id=bed.id, type=step["task_type"],
                        status="open", description=f"Discharge {bed.bed_number}: {item['label']}. {item['detail']}",
                        due_at=ctx.now + timedelta(minutes=60))
            db.add(task)
            db.flush()
            item["task_id"] = task.id
            tasks.append(task)
        checklist = DischargeChecklist(encounter_id=enc.id, items=items, status="in_progress",
                                       created_by_agent=discharge_agent.name)
        db.add(checklist)
        ready = discharge_agent.expected_ready(ctx.now)
        old = bed.status
        if bed.status == "occupied":
            bed.status = "freeing"
        bed.expected_free_at = ready + timedelta(minutes=CLEANING_MINUTES)
        for role, title, ward_id in (("doctor", "Discharge summary to sign", None),
                                     ("nurse", "Discharge started: pharmacy & transport", ward.id),
                                     ("bed_manager", "Discharge started: billing / PM-JAY", None)):
            _notify(db, enc.hospital_id, role, title,
                    f"{patient.full_name}, bed {bed.bed_number} ({ward.name}). Steps run in parallel; "
                    f"expected ready by {ready.astimezone(IST):%H:%M}.", ward_id)
        record_audit(db, actor_type="agent", action="discharge.checklist_started", entity_type="encounter",
                     entity_id=enc.id, correlation_id=ctx.scope,
                     details={"agent": discharge_agent.name, "task_ids": [t.id for t in tasks],
                              "pmjay": items[2].get("pmjay")})
        chain = chain_id(enc.id)
        await emit(db, ctx, "discharge.checklist_started", "ipd.discharge_ordered", chain, discharge_agent.name,
                   encounter_id=enc.id, bed_id=bed.id, steps=[i["key"] for i in items],
                   expected_ready_at=ready.isoformat())
        for t in tasks:
            await emit(db, ctx, "task.created", "ipd.discharge_ordered", chain, discharge_agent.name,
                       task_id=t.id, type=t.type, bed_id=bed.id, encounter_id=enc.id, created_by=discharge_agent.name)
        await emit(db, ctx, "bed.status_changed", "ipd.discharge_ordered", chain, bed_agent.name,
                   bed_id=bed.id, bed_number=bed.bed_number, ward=ward.name, old=old, new=bed.status,
                   expected_free_at=as_utc(bed.expected_free_at).isoformat())


async def on_task_completed(event: DomainEvent) -> None:
    p = event.payload
    key = {"pharmacy": "pharmacy", "billing": "billing", "transport": "transport"}.get(p.get("type"))
    if key and p.get("encounter_id"):
        await mark_step(p["encounter_id"], key, caused_by="task.completed")


async def on_summary_signed(event: DomainEvent) -> None:
    await mark_step(event.payload["encounter_id"], "summary", caused_by="discharge.summary_signed")


async def mark_step(encounter_id: int, key: str, caused_by: str) -> None:
    with _sessions()() as db:
        checklist = db.scalar(select(DischargeChecklist).where(
            DischargeChecklist.encounter_id == encounter_id,
            DischargeChecklist.created_by_agent == discharge_agent.name))
        if checklist is None:
            return
        enc = db.get(Encounter, encounter_id)
        ctx = _ctx(db, enc.hospital_id)
        items = [dict(i) for i in checklist.items]
        item = next((i for i in items if i["key"] == key), None)
        if item is None or item["status"] == "done":
            return
        item["status"], item["done_at"] = "done", ctx.now.isoformat()
        checklist.items = items
        progress = discharge_agent.progress(items)
        chain = chain_id(encounter_id)
        await emit(db, ctx, "discharge.step_completed", caused_by, chain, discharge_agent.name,
                   encounter_id=encounter_id, step=key, done=progress["done"], total=progress["total"])
        if progress["done"] == progress["total"]:
            checklist.status = "ready"
            bed = db.get(Bed, enc.bed_id)
            _notify(db, enc.hospital_id, "nurse", "Patient ready to leave",
                    f"All discharge steps are done for bed {bed.bed_number}. Record when the patient leaves.",
                    enc.ward_id)
            await emit(db, ctx, "discharge.ready", "discharge.step_completed", chain, discharge_agent.name,
                       encounter_id=encounter_id, bed_id=enc.bed_id)
        db.commit()


async def on_discharged(event: DomainEvent) -> None:
    p = event.payload
    with _sessions()() as db:
        bed = db.get(Bed, p["bed_id"])
        if bed is None or bed.status == "cleaning":
            return
        ctx = _ctx(db, p["hospital_id"])
        old = bed.status
        bed.status, bed.current_patient_id, bed.expected_free_at = "cleaning", None, None
        tasks = bed_agent.on_status_changed(db, bed, hospital_id=ctx.hospital.id, old=old, new="cleaning",
                                            now=ctx.now, correlation_id=ctx.scope)
        ward = db.get(Ward, bed.ward_id)
        chain = p.get("chain")
        await emit(db, ctx, "bed.status_changed", "ipd.discharged", chain, bed_agent.name, bed_id=bed.id,
                   bed_number=bed.bed_number, ward=ward.name, old=old, new="cleaning")
        for t in tasks:
            await emit(db, ctx, "task.created", "ipd.discharged", chain, bed_agent.name, task_id=t.id,
                       type=t.type, bed_id=bed.id, created_by=bed_agent.name)


async def on_bed_status_changed(event: DomainEvent) -> None:
    p = event.payload
    if p.get("new") != "free" or not p.get("hospital_id") or p.get("caused_by"):
        return
    with _sessions()() as db:
        bed = db.get(Bed, p["bed_id"])
        if bed is None:
            return
        ctx = _ctx(db, p["hospital_id"])
        ward_ids = {bed.ward_id}
        for rule in db.scalars(select(WardRule)):
            if bed.ward_id in (rule.overflow_ward_ids or []):
                ward_ids.add(rule.ward_id)  # wards that may overflow into this bed
        waiting = list(db.scalars(select(BedRequest).where(
            BedRequest.hospital_id == ctx.hospital.id, BedRequest.status == "waiting",
            BedRequest.requested_ward_id.in_(ward_ids)).order_by(BedRequest.requested_at)))
        last = db.scalar(select(Encounter).where(Encounter.bed_id == bed.id, Encounter.type == "ipd",
                                                 Encounter.ended_at.is_not(None))
                         .order_by(Encounter.ended_at.desc()).limit(1))
        chain = chain_id(last.id) if last else None
        if waiting:
            first_wait = round((ctx.now - as_utc(waiting[0].requested_at)).total_seconds() / 60)
            _notify(db, ctx.hospital.id, "bed_manager", f"Bed {bed.bed_number} is free",
                    f"{len(waiting)} patient(s) are waiting for this ward (longest {first_wait} min). "
                    "Open the command centre to plan the assignment.")
        await emit(db, ctx, "bed.available", "bed.status_changed", chain, "planning_agent", bed_id=bed.id,
                   bed_number=bed.bed_number, waiting_for_ward=len(waiting))
