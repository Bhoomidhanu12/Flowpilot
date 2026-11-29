"""Smart OPD: tokens, patients, front-desk actions, displays, queue updates."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.agents.bed_agent import IST, as_utc
from backend.agents.opd_knowledge import DEPARTMENTS, DEPT_NAME_TO_CODE, mask_name, mask_phone
from backend.agents.queue_agent import queue_agent, todays_tokens
from backend.harness.approval import ApprovalDenied, authorize
from backend.models import Encounter, OpdChat, OpdRegistration, OpdToken, Patient, User
from backend.services.audit import emit_event, record_audit
from backend.services.channels import deliver
from backend.services.config import get_settings
from backend.services.hospital_state import HospitalContext


class OpdError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


# --------------------------------------------------------------- mock ABHA
def abha_lookup(db: Session, abha: str) -> dict[str, Any] | None:
    """Mock ABHA registry: finds a (synthetic) patient by ABHA number.

    Like the real ABDM flow it reveals only masked details, and linking needs
    an OTP. The demo OTP is ``ABHA_MOCK_OTP``; no real ABDM call is made.
    """
    p = db.scalar(select(Patient).where(Patient.abha_id == abha))
    if p is None:
        return None
    return {"patient_id": p.id, "masked_name": mask_name(p.full_name),
            "year_of_birth": (p.date_of_birth or "")[:4] or None, "sex": p.sex}


def abha_otp_ok(otp: str) -> bool:
    return re.sub(r"\D", "", otp) == get_settings().abha_mock_otp


# ------------------------------------------------------------------ tokens
def _next_token_number(db: Session, ctx: HospitalContext, code: str) -> str:
    name = DEPARTMENTS[code]["en"]
    highest = 0
    for t in todays_tokens(db, ctx.hospital.id, ctx.now, name):
        m = re.search(r"(\d+)$", t.token_number)
        if m:
            highest = max(highest, int(m.group(1)))
    return f"{code}-{highest + 1:04d}"


def _find_or_create_patient(db: Session, ctx: HospitalContext, data: dict[str, Any]) -> Patient:
    if data.get("abha_patient_id"):
        p = db.get(Patient, data["abha_patient_id"])
        if p is not None:
            if not p.phone and data.get("phone"):
                p.phone = data["phone"]
            return p
    if data.get("phone"):
        p = db.scalar(select(Patient).where(
            Patient.hospital_id == ctx.hospital.id, Patient.phone == data["phone"],
            func.lower(Patient.full_name) == data["name"].lower()))
        if p is not None:
            return p
    birth_year = ctx.now.astimezone(IST).year - int(data["age"])
    p = Patient(hospital_id=ctx.hospital.id, full_name=data["name"], sex=data.get("gender"),
                date_of_birth=date(birth_year, 7, 1).isoformat(), phone=data.get("phone"),
                is_synthetic=True)  # demo deployment: treat chat registrations as test data
    db.add(p)
    db.flush()
    return p


async def register(db: Session, ctx: HospitalContext, chat: OpdChat | None, data: dict[str, Any]) -> OpdRegistration:
    """Create (or reuse) the patient, an OPD encounter and a token."""
    patient = _find_or_create_patient(db, ctx, data)
    code = data["department"]
    now = ctx.now
    enc = Encounter(patient_id=patient.id, hospital_id=ctx.hospital.id, type="opd", status="waiting", started_at=now)
    db.add(enc)
    db.flush()
    token = OpdToken(encounter_id=enc.id, token_number=_next_token_number(db, ctx, code),
                     department=DEPARTMENTS[code]["en"], status="waiting", issued_at=now)
    db.add(token)
    db.flush()
    reg = OpdRegistration(
        hospital_id=ctx.hospital.id, chat_id=chat.id if chat else None, patient_id=patient.id,
        encounter_id=enc.id, token_id=token.id, status="registered", language=data.get("language", "en"),
        symptoms=data["symptoms"], suggested_department=data.get("suggested"),
        suggestion_reasons=data.get("reasons", []), department=code,
        department_set_by="patient", red_flags=data.get("red_flags", []),
        abha_status=data.get("abha_status", "not_given"), channel=chat.channel if chat else "web",
        registered_at=now)
    db.add(reg)
    db.flush()
    if chat:
        chat.registration_id = reg.id
    record_audit(db, actor_type="agent", action="opd.registered", entity_type="opd_registration",
                 entity_id=reg.id, correlation_id=ctx.scope, details={
                     "agent": "registration_agent", "token": token.token_number, "department": code,
                     "suggested": data.get("suggested"), "channel": reg.channel})
    await _event(db, ctx, "opd.token_issued", encounter_id=enc.id, patient_id=patient.id,
                 token=token.token_number, department=code, source="self_registration")
    return reg


def record_emergency(db: Session, ctx: HospitalContext, chat: OpdChat | None, data: dict[str, Any]) -> OpdRegistration:
    reg = OpdRegistration(
        hospital_id=ctx.hospital.id, chat_id=chat.id if chat else None, status="emergency_redirect",
        language=data.get("language", "en"), symptoms=data["symptoms"], red_flags=data.get("red_flags", []),
        suggested_department=None, department=None, channel=chat.channel if chat else "web",
        registered_at=ctx.now)
    db.add(reg)
    db.flush()
    record_audit(db, actor_type="agent", action="opd.emergency_redirect", entity_type="opd_registration",
                 entity_id=reg.id, correlation_id=ctx.scope, details={"red_flags": reg.red_flags})
    return reg


def token_status(db: Session, ctx: HospitalContext, reg: OpdRegistration) -> dict[str, Any] | None:
    token = db.get(OpdToken, reg.token_id) if reg.token_id else None
    if token is None:
        return None
    return queue_agent.status(db, token, ctx.hospital.id, ctx.now).to_json()


# --------------------------------------------------------- queue updates
async def notify_department(db: Session, ctx: HospitalContext, department_name: str) -> int:
    """Send milestone updates ("5 patients ahead") to chats waiting in a department."""
    from backend.agents.registration_agent import queue_update_message

    sent = 0
    tokens = [t for t in todays_tokens(db, ctx.hospital.id, ctx.now, department_name)
              if t.status in ("waiting", "called")]
    if not tokens:
        return 0
    regs = {r.token_id: r for r in db.scalars(select(OpdRegistration).where(
        OpdRegistration.token_id.in_([t.id for t in tokens]), OpdRegistration.chat_id.is_not(None)))}
    for t in tokens:
        reg = regs.get(t.id)
        if reg is None:
            continue
        chat = db.get(OpdChat, reg.chat_id)
        if chat is None:
            continue
        status = queue_agent.status(db, t, ctx.hospital.id, ctx.now)
        data = dict(chat.data or {})
        if t.status == "called":
            if data.get("notified_called") != t.id:
                data["notified_called"] = t.id
                chat.data = data
                await deliver(db, chat, [queue_update_message(chat.language or "en", status, called=True)])
                sent += 1
            continue
        milestone = queue_agent.milestone(status.ahead, data.get("last_notified_ahead"))
        if milestone is not None:
            data["last_notified_ahead"] = milestone
            chat.data = data
            await deliver(db, chat, [queue_update_message(chat.language or "en", status)])
            sent += 1
    return sent


async def notify_all(db: Session, ctx: HospitalContext) -> int:
    names = {t.department for t in todays_tokens(db, ctx.hospital.id, ctx.now) if t.status == "waiting"}
    total = 0
    for name in names:
        total += await notify_department(db, ctx, name)
    return total


# ------------------------------------------------------------- front desk
def _guard_live(ctx: HospitalContext) -> None:
    if ctx.simulation_live:
        raise OpdError(409, "A running simulation controls this hospital's OPD queue; wait for it to finish.")


def _token_row(db: Session, ctx: HospitalContext, t: OpdToken, reg: OpdRegistration | None,
               *, full: bool) -> dict[str, Any]:
    enc = db.get(Encounter, t.encounter_id)
    p = db.get(Patient, enc.patient_id) if enc else None
    row = {
        "id": t.id, "token": t.token_number, "department": DEPT_NAME_TO_CODE.get(t.department, t.department),
        "status": t.status, "issued_at": as_utc(t.issued_at).isoformat(),
        "called_at": as_utc(t.called_at).isoformat() if t.called_at else None,
        "encounter_id": t.encounter_id, "self_registered": reg is not None,
        # measured on the hospital's clock (simulated time for simulated hospitals)
        "waited_minutes": round(max(0.0, ((as_utc(t.called_at) if t.called_at else ctx.now)
                                          - as_utc(t.issued_at)).total_seconds() / 60)),
    }
    if full:
        row["patient"] = {"name": p.full_name, "sex": p.sex, "phone": mask_phone(p.phone),
                          "age": _age(p.date_of_birth, ctx.now), "abha_id": p.abha_id} if p else None
        row["registration"] = registration_json(reg) if reg else None
    return row


def registration_json(reg: OpdRegistration) -> dict[str, Any]:
    return {"id": reg.id, "symptoms": reg.symptoms, "language": reg.language, "channel": reg.channel,
            "suggested_department": reg.suggested_department, "suggestion_reasons": reg.suggestion_reasons,
            "department": reg.department, "department_set_by": reg.department_set_by,
            "red_flags": reg.red_flags, "abha_status": reg.abha_status,
            "registered_at": as_utc(reg.registered_at).isoformat()}


def _age(dob: str | None, now: datetime) -> int | None:
    if not dob:
        return None
    born, today = date.fromisoformat(dob), now.astimezone(IST).date()
    return today.year - born.year - ((today.month, today.day) < (born.month, born.day))


def _regs_by_token(db: Session, token_ids: list[int]) -> dict[int, OpdRegistration]:
    if not token_ids:
        return {}
    return {r.token_id: r for r in db.scalars(select(OpdRegistration).where(OpdRegistration.token_id.in_(token_ids)))}


def front_desk(db: Session, ctx: HospitalContext) -> dict[str, Any]:
    tokens = todays_tokens(db, ctx.hospital.id, ctx.now)
    regs = _regs_by_token(db, [t.id for t in tokens])
    departments = []
    for code, names in DEPARTMENTS.items():
        dept_tokens = [t for t in tokens if t.department == names["en"]]
        waiting = [t for t in dept_tokens if t.status == "waiting"]
        serving = [t for t in dept_tokens if t.status == "called"]
        mpp, source = queue_agent.minutes_per_patient(db, ctx.hospital.id, code, ctx.now)
        departments.append({
            "code": code, "name": names["en"], "name_hi": names["hi"],
            "issued": len(dept_tokens), "waiting": len(waiting),
            "completed": sum(t.status == "completed" for t in dept_tokens),
            "now_serving": [t.token_number for t in serving][-3:],
            "minutes_per_patient": round(mpp, 1), "speed_source": source,
            "longest_wait_minutes": round(max(((ctx.now - as_utc(t.issued_at)).total_seconds() / 60
                                               for t in waiting), default=0)),
        })
    # Self-registered tokens first (they carry details), then most recent.
    rows = [_token_row(db, ctx, t, regs.get(t.id), full=True) for t in tokens
            if t.status in ("waiting", "called") or t.id in regs]
    rows.sort(key=lambda r: (not r["self_registered"], r["status"] != "waiting", r["issued_at"]))
    start = ctx.now - timedelta(hours=12)
    emergencies = [registration_json(r) for r in db.scalars(select(OpdRegistration).where(
        OpdRegistration.hospital_id == ctx.hospital.id, OpdRegistration.status == "emergency_redirect",
        OpdRegistration.registered_at >= start).order_by(OpdRegistration.id.desc()).limit(20))]
    return {"hospital": ctx.to_json(), "departments": departments, "tokens": rows[:300],
            "emergency_redirects": emergencies}


def display(db: Session, ctx: HospitalContext) -> dict[str, Any]:
    """Public TV board: token numbers only, no names."""
    tokens = todays_tokens(db, ctx.hospital.id, ctx.now)
    boards = []
    for code, names in DEPARTMENTS.items():
        dept = [t for t in tokens if t.department == names["en"]]
        if not dept:
            continue
        serving = sorted((t for t in dept if t.status == "called"), key=lambda t: as_utc(t.called_at))
        waiting = [t.token_number for t in dept if t.status == "waiting"]
        boards.append({"code": code, "name": names["en"], "name_hi": names["hi"],
                       "now_serving": serving[-1].token_number if serving else None,
                       "next": waiting[:3], "waiting": len(waiting)})
    return {"hospital": ctx.hospital.name.split(" [")[0], "as_of": ctx.now.isoformat(), "boards": boards}


def department_queue(db: Session, ctx: HospitalContext, code: str) -> dict[str, Any]:
    if code not in DEPARTMENTS:
        raise OpdError(404, "Unknown department")
    tokens = [t for t in todays_tokens(db, ctx.hospital.id, ctx.now, DEPARTMENTS[code]["en"])
              if t.status in ("waiting", "called")]
    regs = _regs_by_token(db, [t.id for t in tokens])
    return {"department": code, "name": DEPARTMENTS[code]["en"],
            "tokens": [_token_row(db, ctx, t, regs.get(t.id), full=True) for t in tokens][:60]}


async def call_token(db: Session, ctx: HospitalContext, token: OpdToken, user: User) -> dict[str, Any]:
    _guard_live(ctx)
    if token.status != "waiting":
        raise OpdError(409, f"Token {token.token_number} is {token.status}")
    token.status, token.called_at = "called", ctx.now
    enc = db.get(Encounter, token.encounter_id)
    if enc is not None:
        enc.status = "in_consultation"
    record_audit(db, actor_type="human", actor_user_id=user.id, action="opd.token_called",
                 entity_type="opd_token", entity_id=token.id, correlation_id=ctx.scope,
                 details={"token": token.token_number, "role": user.role})
    await _event(db, ctx, "opd.consult_started", encounter_id=token.encounter_id, token=token.token_number,
                 department=DEPT_NAME_TO_CODE.get(token.department), called_by_user_id=user.id)
    await notify_department(db, ctx, token.department)
    db.commit()
    reg = _regs_by_token(db, [token.id]).get(token.id)
    return _token_row(db, ctx, token, reg, full=True)


async def call_next(db: Session, ctx: HospitalContext, code: str, user: User) -> dict[str, Any]:
    if code not in DEPARTMENTS:
        raise OpdError(404, "Unknown department")
    waiting = [t for t in todays_tokens(db, ctx.hospital.id, ctx.now, DEPARTMENTS[code]["en"])
               if t.status == "waiting"]
    if not waiting:
        raise OpdError(404, "Nobody is waiting in this department")
    return await call_token(db, ctx, waiting[0], user)


async def set_status(db: Session, ctx: HospitalContext, token: OpdToken, status: str, user: User) -> dict[str, Any]:
    _guard_live(ctx)
    if status not in ("completed", "not_seen", "waiting"):
        raise OpdError(422, "Unknown status")
    old = token.status
    token.status = status
    enc = db.get(Encounter, token.encounter_id)
    if enc is not None and status in ("completed", "not_seen"):
        enc.status, enc.ended_at = status, ctx.now
    record_audit(db, actor_type="human", actor_user_id=user.id, action="opd.token_status",
                 entity_type="opd_token", entity_id=token.id, correlation_id=ctx.scope,
                 details={"old": old, "new": status, "role": user.role})
    await _event(db, ctx, "opd.token_status_changed", token=token.token_number, old=old, new=status)
    await notify_department(db, ctx, token.department)
    db.commit()
    return _token_row(db, ctx, token, _regs_by_token(db, [token.id]).get(token.id), full=True)


async def override_department(db: Session, ctx: HospitalContext, token: OpdToken, code: str,
                              user: User) -> dict[str, Any]:
    from backend.agents.registration_agent import department_changed_message

    try:
        authorize("opd.override_department", user, entity=f"token:{token.id}")
    except ApprovalDenied as exc:
        raise OpdError(403, str(exc)) from exc
    if code not in DEPARTMENTS:
        raise OpdError(422, "Unknown department")
    if token.status != "waiting":
        raise OpdError(409, "Only waiting tokens can be moved")
    old_name = token.department
    new_number = _next_token_number(db, ctx, code)  # before moving, so the token doesn't count itself
    token.department, token.token_number = DEPARTMENTS[code]["en"], new_number
    reg = _regs_by_token(db, [token.id]).get(token.id)
    if reg is not None:
        reg.department, reg.department_set_by, reg.overridden_by_user_id = code, "front_desk", user.id
    record_audit(db, actor_type="human", actor_user_id=user.id, action="opd.department_overridden",
                 entity_type="opd_token", entity_id=token.id, correlation_id=ctx.scope,
                 details={"from": DEPT_NAME_TO_CODE.get(old_name), "to": code,
                          "suggested": reg.suggested_department if reg else None, "role": user.role})
    await _event(db, ctx, "opd.department_changed", token=token.token_number, department=code)
    if reg is not None and reg.chat_id:
        chat = db.get(OpdChat, reg.chat_id)
        status = queue_agent.status(db, token, ctx.hospital.id, ctx.now)
        data = dict(chat.data or {})
        data.pop("last_notified_ahead", None)
        chat.data = data
        await deliver(db, chat, [department_changed_message(chat.language or "en", status)])
    await notify_department(db, ctx, old_name)
    db.commit()
    return _token_row(db, ctx, token, reg, full=True)


async def complete_for_encounter(db: Session, ctx: HospitalContext, encounter_id: int) -> None:
    """Called when the doctor signs the consultation note."""
    token = db.scalar(select(OpdToken).where(OpdToken.encounter_id == encounter_id))
    if token is None or token.status == "completed":
        return
    token.status = "completed"
    enc = db.get(Encounter, encounter_id)
    if enc is not None:
        enc.status, enc.ended_at = "completed", ctx.now
    await _event(db, ctx, "opd.consult_completed", encounter_id=encounter_id, token=token.token_number,
                 department=DEPT_NAME_TO_CODE.get(token.department))
    await notify_department(db, ctx, token.department)


def get_token(db: Session, token_id: int, ctx: HospitalContext) -> OpdToken:
    token = db.get(OpdToken, token_id)
    enc = db.get(Encounter, token.encounter_id) if token else None
    if token is None or enc is None or enc.hospital_id != ctx.hospital.id:
        raise OpdError(404, "Token not found")
    return token


async def _event(db: Session, ctx: HospitalContext, event_type: str, **payload: Any) -> None:
    body = {"hospital_id": ctx.hospital.id, **payload}
    if ctx.sim_run is not None:
        body["sim_time"] = ctx.now.astimezone(IST).isoformat(timespec="seconds")
    await emit_event(db, event_type=event_type, payload=body, source="opd",
                     correlation_id=ctx.scope, published_at=ctx.now)
