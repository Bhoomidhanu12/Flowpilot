"""Propose, explain, edit, approve and reject planning-agent plans."""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.agents.bed_agent import IST, as_utc
from backend.agents.plan_explainer import PlanExplainer, localize_option
from backend.agents.planning_agent import (
    BedSlot,
    PlanningAgent,
    PlanningSnapshot,
    WaitingPatient,
    WardState,
)
from backend.harness.approval import ApprovalDenied, authorize, policy
from backend.harness.trace import trace_sync
from backend.models import (
    Bed,
    BedRequest,
    Hospital,
    Notification,
    Plan,
    PlanDetail,
    Task,
    User,
    Ward,
)
from backend.services.audit import emit_event, record_audit
from backend.services.hospital_state import HospitalContext, context_for
from backend.services.planning_inputs import Scenario, build_snapshot

STAFF_LEVERS = {"move_nurse", "call_in"}
BED_APPROVERS = ("bed_manager", "medical_superintendent", "admin")
STAFF_APPROVERS = ("medical_superintendent", "admin")
STALE_AFTER = timedelta(hours=2)

planning_agent = PlanningAgent()


class PlanError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


# ------------------------------------------------------------ serialisation
def snapshot_to_json(snap: PlanningSnapshot) -> dict[str, Any]:
    data = asdict(snap)
    data["as_of"] = snap.as_of.isoformat()
    data["wards"] = {str(k): v for k, v in data["wards"].items()}
    data["ward_delays"] = {str(k): v for k, v in data["ward_delays"].items()}
    return data


def snapshot_from_json(data: dict[str, Any]) -> PlanningSnapshot:
    d = dict(data)
    d["as_of"] = datetime.fromisoformat(d["as_of"])
    d["patients"] = [WaitingPatient(**p) for p in d["patients"]]
    d["slots"] = [BedSlot(**s) for s in d["slots"]]
    d["wards"] = {int(k): WardState(**w) for k, w in d["wards"].items()}
    d["ward_delays"] = {int(k): v for k, v in d.get("ward_delays", {}).items()}
    for extra in ("summary", "scoring"):  # stored alongside, not part of the snapshot
        d.pop(extra, None)
    return PlanningSnapshot(**d)


def approval_action(option: dict[str, Any]) -> str:
    kinds = {l["kind"] for l in option["levers"]}
    staff = kinds & STAFF_LEVERS or any(
        l["kind"] == "discharge_lounge" and l["details"].get("from_ward_id") for l in option["levers"])
    return "plan.approve_staff_option" if staff else "plan.approve_bed_option"


def required_roles(option: dict[str, Any]) -> tuple[str, ...]:
    return policy(approval_action(option)).roles


def _authorize(action: str, user: User, entity: str) -> None:
    try:
        authorize(action, user, entity=entity)
    except ApprovalDenied as exc:
        raise PlanError(403, str(exc)) from exc


def serialize(plan: Plan, detail: PlanDetail) -> dict[str, Any]:
    return {
        "id": plan.id,
        "hospital_id": plan.hospital_id,
        "status": plan.status,
        "created_by_agent": plan.created_by_agent,
        "recommendation": plan.recommendation,
        "as_of": as_utc(detail.as_of).isoformat(),
        "scenario": detail.scenario,
        "situation": detail.snapshot.get("summary", {}),
        "recommended_option": detail.recommended_option,
        "options": [{**localize_option(o), "requires_role": list(required_roles(o))}
                    for o in detail.options],
        "explanations": detail.explanations,
        "approved_option": detail.approved_option,
        "edited": detail.edited,
        "decision_note": detail.decision_note,
        "decision_at": as_utc(plan.decision_at).isoformat() if plan.decision_at else None,
        "execution": detail.execution,
        "scoring": detail.snapshot.get("scoring"),
    }


def _load(db: Session, plan_id: int) -> tuple[Plan, PlanDetail]:
    plan = db.get(Plan, plan_id)
    detail = db.get(PlanDetail, plan_id)
    if plan is None or detail is None:
        raise PlanError(404, f"Plan {plan_id} not found")
    return plan, detail


def _option(detail: PlanDetail, option_id: str) -> dict[str, Any]:
    for o in detail.options:
        if o["id"] == option_id:
            return o
    raise PlanError(404, f"Option {option_id} not found")


def _plan_set(detail: PlanDetail) -> dict[str, Any]:
    return {"situation": detail.snapshot.get("summary", {}), "options": detail.options,
            "recommended_option": detail.recommended_option}


# ------------------------------------------------------------------ propose
async def propose(db: Session, ctx: HospitalContext, *, scenario: Scenario | None, user: User | None,
                  language: str = "en", explainer: PlanExplainer | None = None) -> dict[str, Any]:
    snap = build_snapshot(db, ctx, scenario)
    with trace_sync("planning_agent", user_id=user.id if user else None, scope=ctx.scope,
                    input={"scenario": scenario.active() if scenario else {}, "patients": len(snap.patients),
                           "slots": len(snap.slots)}) as t:
        plan_set = planning_agent.plan(snap)
        rec_scores = next(o for o in plan_set["options"] if o["id"] == plan_set["recommended_option"])["scores"]
        t.finish(output={"recommended": plan_set["recommended_option"], "options": len(plan_set["options"]),
                         "scores": rec_scores}, source="optimiser")
    rec = plan_set["recommended_option"]
    rec_option = next(o for o in plan_set["options"] if o["id"] == rec)
    explanation = await (explainer or PlanExplainer()).explain(plan_set, rec, language)
    sc = rec_option["scores"]
    plan = Plan(
        hospital_id=ctx.hospital.id, created_by_agent=planning_agent.name,
        recommendation=f"Option {rec}: {rec_option['title']}",
        reasons=[l["description"] for l in rec_option["levers"]] + [
            f"Expected wait {sc['expected_wait_minutes']} min; high-priority "
            f"{sc['high_priority_wait_minutes']} min; {sc['unplaced']} unplaced"],
        alternatives=[f"Option {o['id']}: {o['title']}" for o in plan_set["options"] if o["id"] != rec],
        status="proposed",
    )
    db.add(plan)
    db.flush()
    stored = snapshot_to_json(snap)
    stored["summary"] = plan_set["situation"]
    stored["scoring"] = plan_set["scoring"]
    detail = PlanDetail(
        plan_id=plan.id, hospital_id=ctx.hospital.id, scenario=snap.scenario, snapshot=stored,
        options=plan_set["options"], recommended_option=rec,
        explanations={rec: {language: explanation}}, as_of=ctx.now,
        proposed_by_user_id=user.id if user else None,
    )
    db.add(detail)
    record_audit(db, actor_type="agent", action="plan.proposed", entity_type="plan", entity_id=plan.id,
                 correlation_id=ctx.scope, details={
                     "agent": planning_agent.name, "recommended": rec, "scenario": snap.scenario,
                     "requested_by_user_id": user.id if user else None,
                     "options": {o["id"]: o["scores"]["composite"] for o in plan_set["options"]}})
    await _event(db, ctx, "plan.proposed", plan_id=plan.id, recommended=rec,
                 options=len(plan_set["options"]), what_if=bool(snap.scenario))
    return serialize(plan, detail)


async def explanation(db: Session, plan_id: int, option_id: str, language: str,
                      explainer: PlanExplainer | None = None) -> dict[str, Any]:
    plan, detail = _load(db, plan_id)
    _option(detail, option_id)
    cached = (detail.explanations or {}).get(option_id, {}).get(language)
    if cached:
        return cached
    text = await (explainer or PlanExplainer()).explain(_plan_set(detail), option_id, language)
    explanations = dict(detail.explanations or {})
    explanations[option_id] = {**explanations.get(option_id, {}), language: text}
    detail.explanations = explanations
    db.commit()
    return text


# --------------------------------------------------------------------- edit
async def edit(db: Session, plan_id: int, option_id: str, assignments: list[dict[str, Any]],
               user: User) -> dict[str, Any]:
    plan, detail = _load(db, plan_id)
    if plan.status != "proposed":
        raise PlanError(409, f"Plan is {plan.status}; only proposed plans can be edited")
    _authorize("plan.edit", user, f"plan:{plan_id}")
    option = _option(detail, option_id)
    snap = snapshot_from_json(detail.snapshot)
    try:
        edited = planning_agent.rescore(snap, option, assignments)
    except ValueError as exc:
        raise PlanError(422, str(exc)) from exc
    before = {a["patient_key"]: a["slot_key"] for a in option["assignments"]}
    after = {a["patient_key"]: a["slot_key"] for a in edited["assignments"]}
    changes = [{"patient_key": k, "from": before.get(k), "to": after.get(k)}
               for k in sorted(set(before) | set(after)) if before.get(k) != after.get(k)]
    detail.options = [edited if o["id"] == option_id else o for o in detail.options]
    explanations = dict(detail.explanations or {})
    explanations.pop(option_id, None)  # numbers changed: re-explain on demand
    detail.explanations = explanations
    detail.edited = True
    ctx = _ctx(db, plan)
    record_audit(db, actor_type="human", actor_user_id=user.id, action="plan.edited",
                 entity_type="plan", entity_id=plan.id, correlation_id=ctx.scope,
                 details={"option": option_id, "changes": changes, "role": user.role,
                          "scores_after": edited["scores"]})
    await _event(db, ctx, "plan.edited", plan_id=plan.id, option=option_id, changes=len(changes))
    return serialize(plan, detail)


def _ctx(db: Session, plan: Plan) -> HospitalContext:
    return context_for(db, db.get(Hospital, plan.hospital_id))


# ------------------------------------------------------------------- reject
async def reject(db: Session, plan_id: int, user: User, reason: str | None) -> dict[str, Any]:
    plan, detail = _load(db, plan_id)
    if plan.status != "proposed":
        raise PlanError(409, f"Plan is already {plan.status}")
    ctx = _ctx(db, plan)
    _authorize("plan.reject", user, f"plan:{plan_id}")
    plan.status, plan.decision_at = "rejected", ctx.now
    plan.approved_by_user_id = user.id
    detail.decision_note = reason
    record_audit(db, actor_type="human", actor_user_id=user.id, action="plan.rejected",
                 entity_type="plan", entity_id=plan.id, correlation_id=ctx.scope,
                 details={"reason": reason, "role": user.role})
    await _event(db, ctx, "plan.rejected", plan_id=plan.id, reason=reason)
    return serialize(plan, detail)


# ------------------------------------------------------------------ approve
async def approve(db: Session, plan_id: int, option_id: str, user: User, note: str | None) -> dict[str, Any]:
    plan, detail = _load(db, plan_id)
    if plan.status != "proposed":
        raise PlanError(409, f"Plan is already {plan.status}")
    option = _option(detail, option_id)
    action = approval_action(option)
    try:
        authorize(action, user, entity=f"plan:{plan_id}:{option_id}")
    except ApprovalDenied as exc:
        raise PlanError(403, f"Option {option_id} changes staffing; it needs approval by: "
                             + ", ".join(r.replace("_", " ") for r in policy(action).roles)) from exc
    ctx = _ctx(db, plan)
    if ctx.now - as_utc(detail.as_of) > STALE_AFTER:
        raise PlanError(409, "This plan is more than 2 hours old; generate a new one")
    advisory = ctx.simulation_live
    now = ctx.now
    snap = snapshot_from_json(detail.snapshot)
    slots = {s.key: s for s in snap.slots}
    wards = {w.id: w for w in db.scalars(select(Ward).where(Ward.hospital_id == plan.hospital_id))}
    tasks: list[Task] = []
    skipped: list[dict[str, Any]] = []
    bed_events: list[dict[str, Any]] = []
    incoming: dict[int, list[str]] = {}

    def task(kind: str, text: str, *, bed_id=None, encounter_id=None, due_in: float = 30) -> None:
        t = Task(hospital_id=plan.hospital_id, type=kind, status="open", description=text,
                 bed_id=bed_id, encounter_id=encounter_id, due_at=now + timedelta(minutes=due_in))
        db.add(t)
        tasks.append(t)

    # 1. bed assignments
    for a in option["assignments"]:
        if a["hypothetical"]:
            skipped.append({"patient": a["patient"], "reason": "hypothetical (what-if) patient or bed"})
            continue
        req = db.get(BedRequest, a["request_id"])
        bed = db.get(Bed, a["bed_id"])
        if req is None or req.status != "waiting":
            skipped.append({"patient": a["patient"], "reason": "no longer waiting for a bed"})
            continue
        if bed is None or (a["slot_kind"] == "free" and bed.status != "free"):
            skipped.append({"patient": a["patient"], "reason": f"bed {a['bed_number']} is no longer free"})
            continue
        if not advisory:
            if a["slot_kind"] == "free":
                old = bed.status
                bed.status, bed.current_patient_id = "reserved", req.patient_id
                bed_events.append({"bed_id": bed.id, "bed_number": bed.bed_number,
                                   "ward": a["ward"], "old": old, "new": "reserved"})
            req.status, req.assigned_bed_id, req.assigned_at = "assigned", bed.id, now
        when = "" if a["slot_kind"] == "free" else f" when it is free (expected in about {a['bed_ready_in_minutes']} min)"
        task("transport", f"Move {a['patient']} (triage {a['triage'] or 'n/a'}) from "
             f"{'ED' if a['source'] == 'ed' else 'OPD'} to bed {a['bed_number']}, {a['ward']}{when}",
             bed_id=bed.id, encounter_id=a["encounter_id"], due_in=a["expected_wait_minutes"])
        incoming.setdefault(a["ward_id"], []).append(a["bed_number"])

    # 2. operational levers
    notifications: list[Notification] = []

    def notify(role: str, title: str, body: str, ward_id: int | None = None) -> None:
        n = Notification(hospital_id=plan.hospital_id, recipient_role=role, ward_id=ward_id,
                         plan_id=plan.id, title=title, body=body)
        db.add(n)
        notifications.append(n)

    for lever in option["levers"]:
        d = lever["details"]
        if lever["kind"] == "fast_track":
            for key in d["bed_slot_keys"]:
                s = slots.get(key)
                if s is None or s.hypothetical:
                    continue
                task("pharmacy", f"Priority discharge medicines for bed {s.bed_number}",
                     bed_id=s.bed_id, encounter_id=s.discharge_encounter_id)
                task("billing", f"Priority billing clearance for bed {s.bed_number}",
                     bed_id=s.bed_id, encounter_id=s.discharge_encounter_id)
            notify("doctor", "Fast-track discharges",
                   f"Please complete discharge summaries for {len(d['bed_slot_keys'])} patients "
                   "with a discharge order (pharmacy and billing have been prioritised).")
        elif lever["kind"] == "discharge_lounge":
            for key in d["bed_slot_keys"]:
                s = slots.get(key)
                if s is None or s.hypothetical:
                    continue
                task("transport", f"Move discharged patient from bed {s.bed_number} to the discharge lounge",
                     bed_id=s.bed_id, encounter_id=s.discharge_encounter_id)
                task("cleaning", f"Clean bed {s.bed_number} after the patient moves to the lounge",
                     bed_id=s.bed_id, due_in=45)
            notify("nurse", "Discharge lounge opened",
                   f"Staffed by {d['staffed_by']}. {len(d['bed_slot_keys'])} patients will wait there "
                   "for transport.", d.get("from_ward_id"))
        elif lever["kind"] == "move_nurse":
            body = f"Move one nurse from {d['from_ward']} to {d['to_ward']} for the rest of this shift."
            notify("medical_superintendent", "Nurse redeployment approved", body)
            notify("nurse", "Nurse redeployment", body, d["from_ward_id"])
            notify("nurse", "Nurse redeployment", body, d["to_ward_id"])
        elif lever["kind"] == "call_in":
            parts = []
            if d.get("nurse_ward"):
                parts.append(f"one on-call nurse for {d['nurse_ward']}")
            if d.get("doctors"):
                parts.append(f"{d['doctors']} on-call ED doctor(s)")
            notify("medical_superintendent", "Call in on-call staff", "Please call in " + " and ".join(parts) + ".")

    for ward_id, beds in incoming.items():
        notify("nurse", f"{len(beds)} admission(s) coming",
               f"Beds {', '.join(beds)} in {wards[ward_id].name if ward_id in wards else 'your ward'} "
               "have been allocated by the approved plan.", ward_id)
    notify("bed_manager", f"Plan #{plan.id} approved (option {option_id})",
           f"{len(tasks)} tasks created; {len(skipped)} items skipped."
           + (" Advisory only: the simulation controls bed status." if advisory else ""))

    db.flush()
    plan.status, plan.approved_by_user_id, plan.decision_at = "executed", user.id, now
    detail.approved_option, detail.decision_note = option_id, note
    detail.execution = {
        "mode": "advisory" if advisory else "applied",
        "tasks": [{"id": t.id, "type": t.type, "description": t.description} for t in tasks],
        "notifications": [{"id": n.id, "role": n.recipient_role, "title": n.title} for n in notifications],
        "skipped": skipped,
    }
    record_audit(db, actor_type="human", actor_user_id=user.id, action="plan.approved",
                 entity_type="plan", entity_id=plan.id, correlation_id=ctx.scope,
                 details={"option": option_id, "note": note, "role": user.role, "edited": detail.edited})
    record_audit(db, actor_type="system", action="plan.executed", entity_type="plan", entity_id=plan.id,
                 correlation_id=ctx.scope, details={
                     "mode": detail.execution["mode"], "task_ids": [t.id for t in tasks],
                     "notification_ids": [n.id for n in notifications], "skipped": skipped})
    for be in bed_events:
        await _event(db, ctx, "bed.status_changed", **be, changed_by_user_id=user.id)
    for t in tasks:
        await _event(db, ctx, "task.created", task_id=t.id, type=t.type, bed_id=t.bed_id,
                     created_by=f"plan {plan.id}")
    await _event(db, ctx, "plan.executed", plan_id=plan.id, option=option_id,
                 tasks=len(tasks), mode=detail.execution["mode"])
    return serialize(plan, detail)


async def _event(db: Session, ctx: HospitalContext, event_type: str, **payload: Any) -> None:
    body = {"hospital_id": ctx.hospital.id, **payload}
    if ctx.sim_run is not None:
        body["sim_time"] = ctx.now.astimezone(IST).isoformat(timespec="seconds")
    await emit_event(db, event_type=event_type, payload=body, source="planning",
                     correlation_id=ctx.scope, published_at=ctx.now)


def list_plans(db: Session, hospital_id: int, limit: int = 20) -> list[dict[str, Any]]:
    rows = db.execute(select(Plan, PlanDetail).join(PlanDetail, PlanDetail.plan_id == Plan.id)
                      .where(Plan.hospital_id == hospital_id).order_by(Plan.id.desc()).limit(limit)).all()
    return [{"id": p.id, "status": p.status, "recommendation": p.recommendation,
             "as_of": as_utc(d.as_of).isoformat(), "what_if": bool(d.scenario),
             "approved_option": d.approved_option} for p, d in rows]


def list_notifications(db: Session, hospital_id: int, role: str, limit: int = 30) -> list[dict[str, Any]]:
    q = select(Notification).where(Notification.hospital_id == hospital_id)
    if role not in ("admin", "medical_superintendent", "bed_manager"):
        q = q.where(Notification.recipient_role == role)
    return [{"id": n.id, "role": n.recipient_role, "ward_id": n.ward_id, "plan_id": n.plan_id,
             "title": n.title, "body": n.body, "created_at": as_utc(n.created_at).isoformat()}
            for n in db.scalars(q.order_by(Notification.id.desc()).limit(limit))]
