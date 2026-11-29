"""Demo mode: a ~3-minute scripted scenario run against the real services.

Each scene calls the same service functions the pages use, acting as a demo
persona (synthetic doctor / nurse accounts) or as the signed-in medical
superintendent who pressed Play. Nothing is faked: every scene leaves the same
records, audit entries and events as doing it by hand. Approval still happens
only because a human (the MS) pressed Play and the scene says so on screen.
"""

from __future__ import annotations

import secrets
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.agents.copilot import Copilot
from backend.models import Encounter, OpdChat, OpdRegistration, User
from backend.services import discharge as discharge_svc
from backend.services import district as district_svc
from backend.services import opd_chat
from backend.services import plans as plan_svc
from backend.services import reports as reports_svc
from backend.services import scribe as scribe_svc
from backend.services.audit import record_audit
from backend.services.hospital_state import HospitalContext


class DemoError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


# key, title, seconds on screen, page to open
SCENES: list[dict[str, Any]] = [
    {"key": "intro", "title": "A Monday morning at a government hospital in Indore", "seconds": 10, "link": "/command"},
    {"key": "whatsapp", "title": "1 · A patient registers on WhatsApp, in Hindi", "seconds": 30, "link": "/front-desk"},
    {"key": "scribe", "title": "2 · The doctor consults; the AI scribe drafts, the doctor signs", "seconds": 25, "link": "/doctor"},
    {"key": "crisis", "title": "3 · ED crisis: the MS asks the copilot", "seconds": 25, "link": "/command"},
    {"key": "approve", "title": "4 · A human approves the plan", "seconds": 20, "link": "/command"},
    {"key": "chain", "title": "5 · A discharge order starts the event chain", "seconds": 25, "link": "/discharge"},
    {"key": "reports", "title": "6 · Reports write themselves (draft for review)", "seconds": 25, "link": "/reports"},
    {"key": "district", "title": "7 · District: 108 finds the nearest free ICU bed", "seconds": 20, "link": "/district"},
]
SCRIPT = [
    ("नमस्ते", None), ("सुनीता वर्मा", None), ("34", None), ("महिला", None), ("हाँ", None), ("छोड़ें", None),
    ("तीन दिन से तेज़ बुखार और बदन दर्द, सिर दर्द भी", None), ("हाँ", None),
]
CRISIS = "We have 30 patients waiting, 5 beds free, 2 doctors unavailable. What should we do?"


def _text(x: Any) -> str:
    return str(x.get("text") or x.get("value") or "") if isinstance(x, dict) else str(x)


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit]
    return cut[: max(cut.rfind(". "), cut.rfind("। ")) + 1 or limit].rstrip() + " …"


def _persona(db: Session, role: str) -> User:
    user = db.scalar(select(User).where(User.role == role, User.is_active.is_(True)).order_by(User.id).limit(1))
    if user is None:
        raise DemoError(409, f"No active demo {role.replace('_', ' ')} account. Seed demo users first "
                             "(python -m backend.scripts.seed_demo --users-only).")
    return user


def _state(db: Session, ctx: HospitalContext) -> dict[str, Any]:
    """Demo state lives in the newest demo WhatsApp chat (no extra table)."""
    chat = db.scalar(select(OpdChat).where(OpdChat.chat_key.like("whatsapp:+9100000%"),
                                           OpdChat.hospital_id == ctx.hospital.id).order_by(OpdChat.id.desc()).limit(1))
    return {"chat": chat, "demo": dict((chat.data or {}).get("demo", {})) if chat else {}}


def _remember(db: Session, chat: OpdChat | None, **kw: Any) -> None:
    if chat is None:
        return
    data = dict(chat.data or {})
    data["demo"] = {**data.get("demo", {}), **kw}
    chat.data = data
    db.commit()


async def _intro(db, ctx, user):
    from backend.services import command as command_svc

    k = command_svc.overview(db, ctx)["kpis"]
    return {"lines": [f"{ctx.hospital.name.split(' [')[0]} · synthetic data only.",
                      f"ED: {k['ed_in_department']} patients, {k['ed_waiting_for_bed']} waiting for a bed "
                      f"(longest {k['ed_longest_bed_wait_minutes']} min). Occupancy {k['occupancy_pct']}%.",
                      f"OPD: {k['opd_waiting_now']} waiting. Pending approvals: {k['pending_approvals']}.",
                      "AI suggests; authorised people decide. Watch each step."]}


async def _whatsapp(db, ctx, user):
    sender = f"whatsapp:+9100000{secrets.randbelow(100000):05d}"
    transcript = []
    for text, _ in SCRIPT:
        out = await opd_chat.whatsapp_inbound(db, ctx, sender, text)
        transcript.append({"from": "patient", "text": text})
        transcript.extend({"from": "flowpilot", "text": o.text} for o in out)
    chat = db.scalar(select(OpdChat).where(OpdChat.chat_key == sender))
    reg = db.get(OpdRegistration, chat.registration_id) if chat and chat.registration_id else None
    lines = ["Registration agent: Hindi by default, emergency check on every message, never diagnoses."]
    if reg:
        lines.append(f"Token issued; patient registered as an OPD encounter (#{reg.encounter_id}) in {reg.department}. "
                     "Front desk and the TV queue update at once.")
        _remember(db, chat, encounter_id=reg.encounter_id)
    return {"lines": lines, "chat": transcript[-10:]}


async def _scribe(db, ctx, user):
    st = _state(db, ctx)
    doctor = _persona(db, "doctor")
    enc_id = st["demo"].get("encounter_id")
    if enc_id is None or db.get(Encounter, enc_id) is None:
        raise DemoError(409, "Run the WhatsApp scene first")
    s = scribe_svc.start(db, doctor, consent=True, language="hi", encounter_id=enc_id, language_hint="auto",
                         sample_id="english-fever")
    s = scribe_svc.set_transcript(db, s, "sample", "sample_reference")
    s = await scribe_svc.draft_note(db, s)
    note = dict(s.note or {})
    unclear = [k for k, v in note.items() if scribe_svc.UNCLEAR in str(v)]
    for k in unclear:  # the doctor reviews: drop unclear items in this scripted run
        v = note[k]
        note[k] = [x for x in v if scribe_svc.UNCLEAR not in str(x)] if isinstance(v, list) else ""
    s = await scribe_svc.sign(db, s, doctor, note=note, documents={}, encounter_id=enc_id)
    meds = [m.get("name") for m in note.get("medicines") or [] if isinstance(m, dict)]
    return {"lines": [f"Consent recorded, then the consultation was transcribed ({s.transcript_source}).",
                      f"Draft note by {s.note_source}: assessment “{'; '.join(_text(x) for x in note.get('assessment') or [])[:120]}”.",
                      f"Medicines: {', '.join(filter(None, meds)) or '—'}. Warnings: {len(s.warnings or [])}.",
                      f"{doctor.full_name} reviewed and signed. (Scripted run: on /doctor the Start→Sign clock measures real documentation time.)"
                      + (f" ({len(unclear)} unclear item(s) removed by the doctor.)" if unclear else "")]}


async def _crisis(db, ctx, user):
    st = _state(db, ctx)
    reply = await Copilot().chat(db, ctx, user, CRISIS, [], "en")
    plan = (reply.plan or {}) if isinstance(reply.plan, dict) else {}
    _remember(db, st["chat"], plan_id=plan.get("id"))
    options = [f"{o['id']}: {o.get('title') or o.get('name', '')}" for o in (plan.get("options") or [])][:3]
    return {"lines": [f"MS: “{CRISIS}”", _clip(reply.reply, 600),
                      *(["Options: " + " · ".join(options)] if options else []),
                      f"Plan #{plan.get('id')} is proposed. Nothing changes until someone approves." if plan.get("id")
                      else "No plan was proposed."],
            "tool_calls": [c["name"] for c in reply.tool_calls]}


async def _approve(db, ctx, user):
    st = _state(db, ctx)
    plan_id = st["demo"].get("plan_id")
    if not plan_id:
        raise DemoError(409, "Run the ED crisis scene first")
    plan, detail = plan_svc._load(db, plan_id)
    if plan.status != "proposed":
        return {"lines": [f"Plan #{plan_id} is already {plan.status}."]}
    options = plan_svc._plan_set(detail)["options"]
    rec = plan_svc._plan_set(detail)["recommended_option"]
    order = sorted(options, key=lambda o: o["id"] != rec)
    chosen = next((o for o in order if user.role in plan_svc.required_roles(o)), None)
    if chosen is None:
        raise DemoError(403, "Your role cannot approve any option of this plan")
    await plan_svc.approve(db, plan_id, chosen["id"], user,
                                    "Approved during demo mode (scripted scene, MS pressed Play)")
    _, detail = plan_svc._load(db, plan_id)
    tasks = (detail.execution or {}).get("tasks") or []
    notes = (detail.execution or {}).get("notifications") or []
    return {"lines": [f"{user.full_name} ({user.role.replace('_', ' ')}) approved option {chosen['id']}"
                      + (" (the recommended one)." if chosen["id"] == rec else "."),
                      f"{len(tasks)} task(s) created, {len(notes)} notification(s) sent; every step is in the audit log.",
                      *[f"• {t['description']}" for t in tasks[:4]]]}


async def _chain(db, ctx, user):
    doctor = _persona(db, "doctor")
    rows = [r for r in discharge_svc.inpatients(db, ctx, None) if r.get("status") != "discharge_ordered"]
    rows.sort(key=lambda r: -r["day"])  # longest stay: the likeliest to be ready to go
    if not rows:
        raise DemoError(409, "No inpatient available for a discharge order")
    enc_id = rows[0]["encounter_id"]
    await discharge_svc.sign_order(db, ctx, enc_id, doctor)
    timeline = discharge_svc.chain_timeline(db, ctx, enc_id)
    _remember(db, _state(db, ctx)["chat"], discharge_encounter_id=enc_id)
    return {"lines": [f"{doctor.full_name} signed a discharge order (bed {rows[0].get('bed_number', '?')}).",
                      f"{len(timeline)} events followed without anyone phoning around:",
                      *[f"• {e['type']}" + (f" ({e['detail'].get('type') or e['detail'].get('step')})"
                                            if e["detail"].get("type") or e["detail"].get("step") else "")
                        for e in timeline[:8]],
                      "Pharmacy, billing and transport work in parallel; the bed agent will raise cleaning on departure."]}


async def _reports(db, ctx, user):
    report, review = await reports_svc.generate(db, ctx, user, trigger="manual")
    c = report.content
    bullets = (c.get("executive_summary") or {}).get("en") or []
    return {"lines": [f"Daily report #{report.id} generated as a draft; a human reviews and submits.",
                      *[f"• {b}" for b in bullets[:4]]]}


async def _district(db, ctx, user):
    lat, lon = district_svc.PICKUP_PRESETS["Sanwer village"]
    r = district_svc.ambulance(db, ctx, lat, lon, "icu")
    record_audit(db, actor_type="human", actor_user_id=user.id, action="district.ambulance_mock",
                 entity_type="district", entity_id=None, correlation_id=ctx.scope,
                 details={"need": "icu", "demo": True, "recommended": (r["recommended"] or {}).get("facility_id")})
    db.commit()
    rec, skip = r["recommended"], r["nearest_without_capacity"]
    lines = ["Mock 108 call from Sanwer village: patient needs an ICU bed."]
    if skip:
        lines.append(f"Nearest is {skip['facility']} ({skip['eta_minutes']} min) but it has no free ICU bed.")
    lines.append(f"Send to {rec['facility']}: ETA {rec['eta_minutes']} min, {rec['icu_free']} ICU bed(s) free."
                 if rec else "No facility has a free ICU bed: escalate to the CMHO.")
    return {"lines": lines + ["The CMHO also sees surge alerts on the disease heatmap."]}


HANDLERS: dict[str, Callable[[Session, HospitalContext, User], Awaitable[dict[str, Any]]]] = {
    "intro": _intro, "whatsapp": _whatsapp, "scribe": _scribe, "crisis": _crisis, "approve": _approve,
    "chain": _chain, "reports": _reports, "district": _district,
}


async def run_scene(db: Session, ctx: HospitalContext, key: str, user: User) -> dict[str, Any]:
    if key not in HANDLERS:
        raise DemoError(404, "Unknown scene")
    if ctx.simulation_live and key in ("chain",):
        raise DemoError(409, "A running simulation controls this hospital; wait for it to finish.")
    scene = next(s for s in SCENES if s["key"] == key)
    try:
        out = await HANDLERS[key](db, ctx, user)
    except (scribe_svc.ScribeError, plan_svc.PlanError, discharge_svc.DischargeError) as exc:
        db.rollback()
        raise DemoError(exc.status, str(exc)) from exc
    return {**scene, **out}
