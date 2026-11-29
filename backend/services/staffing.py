"""Roster, absences, and approved replacements."""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.agents.bed_agent import IST, as_utc
from backend.agents.staffing_agent import Candidate, WardLoad, staffing_agent
from backend.harness.approval import ApprovalDenied, authorize
from backend.harness.trace import trace_sync
from backend.models import Bed, Notification, Plan, Shift, Staff, User, Ward, WardRule
from backend.services.audit import record_audit
from backend.services.config import get_settings
from backend.services.hospital_state import HospitalContext
from backend.services.planning_inputs import DEFAULT_RATIO, DEFAULT_RATIOS, current_shift

SHIFT_WINDOWS = {"morning": (time(8), time(14)), "evening": (time(14), time(20)), "night": (time(20), time(8))}


class StaffingError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def shift_window(ctx: HospitalContext, shift: str | None) -> tuple[str, datetime, datetime]:
    shift = shift or current_shift(ctx.now)
    local = ctx.now.astimezone(IST)
    day = local.date()
    if shift == "night" and local.time() < time(8):
        day -= timedelta(days=1)
    start_t, end_t = SHIFT_WINDOWS[shift]
    start = datetime.combine(day, start_t, tzinfo=IST)
    end = datetime.combine(day + (timedelta(days=1) if shift == "night" else timedelta()), end_t, tzinfo=IST)
    return shift, start.astimezone(UTC), end.astimezone(UTC)


def _overlapping(db: Session, hospital_id: int, start: datetime, end: datetime):
    return db.execute(select(Shift, Staff).join(Staff, Staff.id == Shift.staff_id).where(
        Staff.hospital_id == hospital_id, Shift.starts_at < end, Shift.ends_at > start)).all()


def _hours_this_week(db: Session, staff_ids: list[int], now: datetime) -> dict[int, float]:
    out: dict[int, float] = {}
    for sh in db.scalars(select(Shift).where(Shift.staff_id.in_(staff_ids), Shift.status == "present",
                                             Shift.starts_at >= now - timedelta(days=7), Shift.starts_at <= now)):
        out[sh.staff_id] = out.get(sh.staff_id, 0) + (as_utc(sh.ends_at) - as_utc(sh.starts_at)).total_seconds() / 3600
    return out


def _ward_loads(db: Session, ctx: HospitalContext, rows, night: bool) -> dict[int, WardLoad]:
    wards = list(db.scalars(select(Ward).where(Ward.hospital_id == ctx.hospital.id)))
    rules = {r.ward_id: r for r in db.scalars(select(WardRule).where(WardRule.ward_id.in_([w.id for w in wards])))}
    occupied: dict[int, int] = {}
    for b in db.scalars(select(Bed).where(Bed.ward_id.in_([w.id for w in wards]))):
        if b.status in ("occupied", "freeing", "reserved"):
            occupied[b.ward_id] = occupied.get(b.ward_id, 0) + 1
    nurses: dict[int, int] = {}
    for sh, st in rows:
        if st.role == "nurse" and sh.status == "present" and sh.ward_id:
            nurses[sh.ward_id] = nurses.get(sh.ward_id, 0) + 1
    out = {}
    for w in wards:
        r = rules.get(w.id)
        limit = ((r.max_patients_per_nurse_night if night else r.max_patients_per_nurse_day) if r
                 else DEFAULT_RATIOS.get(w.ward_type, DEFAULT_RATIO)[1 if night else 0])
        code = next((st.department for sh, st in rows if sh.ward_id == w.id and st.department), w.name)
        out[w.id] = WardLoad(w.id, w.name, code, w.ward_type, occupied.get(w.id, 0), nurses.get(w.id, 0), limit)
    return out


def roster(db: Session, ctx: HospitalContext, shift: str | None) -> dict[str, Any]:
    shift, start, end = shift_window(ctx, shift)
    rows = _overlapping(db, ctx.hospital.id, start, end)
    hours = _hours_this_week(db, [st.id for _, st in rows], ctx.now)
    loads = _ward_loads(db, ctx, rows, shift == "night")
    wards = []
    for w in sorted(loads.values(), key=lambda w: w.name):
        staff = [{"shift_id": sh.id, "staff_id": st.id, "name": st.full_name, "role": st.role, "status": sh.status,
                  "home": st.department, "hours_this_week": round(hours.get(st.id, 0), 1),
                  "starts_at": as_utc(sh.starts_at).isoformat(), "ends_at": as_utc(sh.ends_at).isoformat()}
                 for sh, st in rows if sh.ward_id == w.ward_id]
        rostered = sum(1 for s in staff if s["role"] == "nurse")
        wards.append({"ward_id": w.ward_id, "ward": w.name, "ward_type": w.ward_type, **w.snapshot(),
                      "rostered_nurses": rostered, "absent": sum(s["status"] == "absent" for s in staff),
                      "staff": sorted(staff, key=lambda s: (s["status"] != "absent", s["name"]))})
    other = {}
    for sh, st in rows:
        if sh.ward_id is None:
            g = other.setdefault(st.department or st.role, {"group": st.department or st.role, "present": 0, "absent": 0})
            g["present" if sh.status == "present" else "absent"] += 1
    return {"hospital": ctx.to_json(), "shift": shift, "starts_at": start.isoformat(), "ends_at": end.isoformat(),
            "weekly_hours_cap": get_settings().staffing_weekly_hours_cap, "wards": wards,
            "other_teams": sorted(other.values(), key=lambda g: g["group"])}


def _guard_live(ctx: HospitalContext) -> None:
    if ctx.simulation_live:
        raise StaffingError(409, "A running simulation controls this hospital's shifts; wait for it to finish.")


def suggestions(db: Session, ctx: HospitalContext, shift_id: int) -> dict[str, Any]:
    absent = db.get(Shift, shift_id)
    if absent is None:
        raise StaffingError(404, "Shift not found")
    staff = db.get(Staff, absent.staff_id)
    if staff.hospital_id != ctx.hospital.id:
        raise StaffingError(404, "Shift not found")
    start, end = as_utc(absent.starts_at), as_utc(absent.ends_at)
    rows = _overlapping(db, ctx.hospital.id, start, end)
    night = current_shift(start + timedelta(minutes=1)) == "night"
    loads = _ward_loads(db, ctx, rows, night)
    if absent.ward_id not in loads:
        raise StaffingError(422, "Replacements are suggested for ward staff")
    on_shift = {st.id: sh.ward_id for sh, st in rows if sh.status == "present" and sh.staff_id != staff.id}
    pool = list(db.scalars(select(Staff).where(Staff.hospital_id == ctx.hospital.id, Staff.role == staff.role,
                                               Staff.is_active.is_(True), Staff.id != staff.id)))
    hours = _hours_this_week(db, [p.id for p in pool], ctx.now)
    last_end: dict[int, datetime] = {}
    for sh in db.scalars(select(Shift).where(Shift.staff_id.in_([p.id for p in pool]), Shift.status == "present",
                                             Shift.ends_at <= start)):
        last_end[sh.staff_id] = max(last_end.get(sh.staff_id, as_utc(sh.ends_at)), as_utc(sh.ends_at))
    busy_elsewhere = {st.id for sh, st in rows if sh.status == "present" and sh.ward_id is None}
    candidates = [Candidate(p.id, p.full_name, p.role, p.department, on_shift.get(p.id),
                            round(hours.get(p.id, 0), 1),
                            (start - last_end[p.id]).total_seconds() / 3600 if p.id in last_end else None)
                  for p in pool if p.id not in busy_elsewhere]
    target = loads[absent.ward_id]
    with trace_sync("staffing_agent", scope=ctx.scope, input={"ward": target.name, "role": staff.role,
                                                              "candidates": len(candidates)}) as t:
        found = staffing_agent.suggest(target=target, role=staff.role,
                                       shift_hours=(end - start).total_seconds() / 3600, wards=loads,
                                       candidates=candidates, weekly_cap=get_settings().staffing_weekly_hours_cap)
        t.finish(output=[f"{s.kind}: {s.name}" for s in found], source="rules")
    return {"absent": {"shift_id": absent.id, "staff_id": staff.id, "name": staff.full_name, "role": staff.role,
                       "ward": target.name, "status": absent.status},
            "ward_now": target.snapshot(), "suggestions": [s.to_json() for s in found],
            "note": "Suggestions only. A manager approves before anyone is moved or called in."}


def mark_absent(db: Session, ctx: HospitalContext, shift_id: int, user: User, reason: str | None) -> dict[str, Any]:
    _guard_live(ctx)
    sh = db.get(Shift, shift_id)
    if sh is None:
        raise StaffingError(404, "Shift not found")
    if sh.status == "absent":
        raise StaffingError(409, "Already marked absent")
    sh.status = "absent"
    record_audit(db, actor_type="human", actor_user_id=user.id, action="staffing.marked_absent",
                 entity_type="shift", entity_id=sh.id, correlation_id=ctx.scope,
                 details={"staff_id": sh.staff_id, "reason": reason, "role": user.role})
    db.commit()
    return suggestions(db, ctx, shift_id)


def approve(db: Session, ctx: HospitalContext, shift_id: int, staff_id: int, user: User) -> dict[str, Any]:
    _guard_live(ctx)
    try:
        authorize("staffing.approve_replacement", user, entity=f"shift:{shift_id}:staff:{staff_id}")
    except ApprovalDenied as exc:
        raise StaffingError(403, str(exc)) from exc
    current = suggestions(db, ctx, shift_id)
    choice = next((s for s in current["suggestions"] if s["staff_id"] == staff_id), None)
    if choice is None:
        raise StaffingError(409, "That suggestion is no longer valid; refresh the suggestions")
    absent = db.get(Shift, shift_id)
    target_ward = db.get(Ward, absent.ward_id)
    person = db.get(Staff, staff_id)
    if choice["kind"] == "redeploy":
        moved = db.scalar(select(Shift).where(Shift.staff_id == staff_id, Shift.status == "present",
                                              Shift.starts_at < absent.ends_at, Shift.ends_at > absent.starts_at))
        from_ward_id = moved.ward_id
        moved.ward_id = target_ward.id
    else:
        from_ward_id = None
        db.add(Shift(staff_id=staff_id, ward_id=target_ward.id, starts_at=absent.starts_at, ends_at=absent.ends_at,
                     status="present"))
    before, after = choice["before"]["target"], choice["after"]["target"]
    text = (f"{'Move' if choice['kind'] == 'redeploy' else 'Call in'} {person.full_name} "
            f"{'from ' + choice['from_ward'] + ' ' if choice['from_ward'] else ''}to {target_ward.name} "
            f"to cover {current['absent']['name']}")
    plan = Plan(hospital_id=ctx.hospital.id, created_by_agent=staffing_agent.name, recommendation=text,
                reasons=choice["reasons"], alternatives=[s["name"] for s in current["suggestions"] if s["staff_id"] != staff_id],
                status="executed", approved_by_user_id=user.id, decision_at=ctx.now)
    db.add(plan)
    db.flush()
    ratio = f"1:{before['patients_per_nurse']} → 1:{after['patients_per_nurse']}"
    for role, ward_id, title in (("nurse", target_ward.id, f"{person.full_name} joins {target_ward.name}"),
                                 ("medical_superintendent", None, "Staffing change approved")):
        db.add(Notification(hospital_id=ctx.hospital.id, recipient_role=role, ward_id=ward_id, plan_id=plan.id,
                            title=title, body=f"{text}. Patients per nurse {ratio}."))
    if from_ward_id:
        db.add(Notification(hospital_id=ctx.hospital.id, recipient_role="nurse", ward_id=from_ward_id, plan_id=plan.id,
                            title=f"{person.full_name} moved to {target_ward.name}",
                            body=f"{text}. Your ward: {choice['before']['donor']['patients_per_nurse']} → "
                                 f"{choice['after']['donor']['patients_per_nurse']} patients per nurse."))
    record_audit(db, actor_type="agent", action="plan.proposed", entity_type="plan", entity_id=plan.id,
                 correlation_id=ctx.scope, details={"agent": staffing_agent.name, "suggestion": choice})
    record_audit(db, actor_type="human", actor_user_id=user.id, action="staffing.replacement_approved",
                 entity_type="plan", entity_id=plan.id, correlation_id=ctx.scope,
                 details={"absent_shift_id": shift_id, "staff_id": staff_id, "kind": choice["kind"], "role": user.role})
    db.commit()
    return {"plan_id": plan.id, "summary": text, "ratio": ratio, "kind": choice["kind"],
            "notifications": 3 if from_ward_id else 2}
