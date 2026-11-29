"""Home dashboards: a common "Hospital today" view plus one dashboard per role.

Spec: docs/specs/13-dashboards.md. Read-only; numbers come from SQL and the agents' rule code.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.agents.bed_agent import as_utc
from backend.models import (
    AgentTrace,
    Bed,
    Encounter,
    Handover,
    MedicationAdministration,
    Plan,
    ScribeSession,
    Task,
    User,
    UserSecurity,
    Ward,
)
from backend.services.hospital_state import HospitalContext, NotFound, resolve_hospital

EVAL_RESULTS = Path(__file__).resolve().parents[2] / "evals" / "results" / "latest.json"
OVERDUE_AFTER = timedelta(minutes=60)
TITLES = {"doctor": "My patients and notes", "nurse": "Ward work this shift", "bed_manager": "Beds and flow",
          "medical_superintendent": "Hospital management", "cmho": "District overview", "admin": "Administration"}


def kpi(label: str, value: Any, link: str, *, unit: str = "", note: str = "", warn: bool = False,
        alert: bool = False) -> dict[str, Any]:
    return {"label": label, "value": value, "unit": unit, "note": note, "link": link,
            "status": "alert" if alert else "warn" if warn else "ok"}


def todo(text: str, count: int, link: str, severity: str = "medium") -> dict[str, Any] | None:
    return {"text": text, "count": count, "link": link, "severity": severity} if count else None


def _clean(items: list[dict[str, Any] | None]) -> list[dict[str, Any]]:
    return [i for i in items if i]


# ------------------------------------------------------------------ shared
def _bed_counts(db: Session, hid: int) -> dict[str, int]:
    rows = db.execute(select(Bed.status, func.count()).join(Ward, Bed.ward_id == Ward.id)
                      .where(Ward.hospital_id == hid).group_by(Bed.status)).all()
    return {status: n for status, n in rows}


def _open_tasks(db: Session, hid: int, *types: str) -> int:
    return db.scalar(select(func.count()).select_from(Task).where(
        Task.hospital_id == hid, Task.type.in_(types), Task.status.in_(("open", "in_progress")))) or 0


def _proposed_plans(db: Session, hid: int) -> int:
    return db.scalar(select(func.count()).select_from(Plan).where(Plan.hospital_id == hid, Plan.status == "proposed")) or 0


def common(db: Session, ctx: HospitalContext, user: User, overview: dict[str, Any]) -> dict[str, Any]:
    from backend.services.plans import list_notifications

    k = overview["kpis"]
    occ = k.get("occupancy_pct")
    return {
        "hospital": ctx.hospital.name.split(" [")[0], "as_of": ctx.now.isoformat(),
        "kpis": [
            kpi("Bed occupancy", occ if occ is not None else "—", "/beds", unit="%" if occ is not None else "",
                note=f"{k['free_beds']} beds free", warn=(occ or 0) >= 90, alert=(occ or 0) >= 97),
            kpi("Beds freeing in 4 h", f"~{round(k['beds_freeing_next_4h'])}", "/beds", note="forecast"),
            kpi("Emergency", k["ed_in_department"], "/command", note=f"{k['ed_waiting_for_bed']} waiting for a bed",
                warn=k["ed_waiting_for_bed"] > 5, alert=k["ed_waiting_for_bed"] > 12),
            kpi("OPD waiting", k["opd_waiting_now"], "/front-desk",
                note=f"median wait {k['opd_wait_median_minutes']} min" if k.get("opd_wait_median_minutes") is not None else "no waits yet"),
        ],
        "alerts": overview["alerts"][:4],
        "notifications": [{"title": n["title"], "body": n["body"], "at": n["created_at"]}
                          for n in list_notifications(db, ctx.hospital.id, user.role, limit=5)],
    }


# ------------------------------------------------------------------- roles
def doctor(db: Session, ctx: HospitalContext, user: User, overview: dict[str, Any]) -> dict[str, Any]:
    from backend.services import discharge

    drafts = db.scalar(select(func.count()).select_from(ScribeSession).where(
        ScribeSession.doctor_user_id == user.id, ScribeSession.status.in_(("transcribed", "drafted")))) or 0
    signed_today = db.scalar(select(func.count()).select_from(ScribeSession).where(
        ScribeSession.doctor_user_id == user.id, ScribeSession.status == "signed",
        ScribeSession.signed_at >= ctx.now - timedelta(hours=24))) or 0
    active = discharge.active(db, ctx)
    # Only checklists FlowPilot runs: simulator-run discharges complete on their own.
    summaries = [a for a in active if a["managed_by"] == "flowpilot"
                 and any(i["key"] == "summary" and not i["done"] for i in a["items"])]
    fc = discharge.forecast(db, ctx)
    likely = round(sum(w["expected"] for w in fc["wards"]))  # expected number, not every candidate
    inpatients = db.scalar(select(func.count()).select_from(Encounter).where(
        Encounter.hospital_id == ctx.hospital.id, Encounter.type == "ipd", Encounter.ended_at.is_(None))) or 0
    return {
        "kpis": [
            kpi("Notes to sign", drafts, "/doctor", note="your drafts", warn=drafts > 0),
            kpi("Notes signed (24 h)", signed_today, "/doctor"),
            kpi("Discharge summaries", len(summaries), "/discharge", note="waiting for a doctor", warn=len(summaries) > 0),
            kpi("Expected discharges tomorrow", f"~{likely}", "/discharge", note=f"of {inpatients} inpatients"),
        ],
        "todo": _clean([todo("Review and sign your draft notes", drafts, "/doctor", "high"),
                        todo("Sign discharge summaries so patients can leave", len(summaries), "/discharge", "high"),
                        todo("Plan tomorrow's discharges on the ward round", likely, "/discharge", "info")]),
        "lists": [{"title": "Discharges waiting for a summary",
                   "rows": [{"text": f"{a['bed_number']} · {a['ward']}", "note": f"{a['done']}/{a['total']} steps done",
                             "link": "/discharge"} for a in summaries[:6]]}],
    }


def nurse(db: Session, ctx: HospitalContext, user: User, overview: dict[str, Any]) -> dict[str, Any]:
    hid = ctx.hospital.id
    drafts = list(db.scalars(select(Handover).where(Handover.hospital_id == hid, Handover.status == "draft",
                                                    Handover.outgoing_user_id == user.id)))
    to_ack = list(db.scalars(select(Handover).where(Handover.hospital_id == hid, Handover.status == "confirmed",
                                                    Handover.outgoing_user_id != user.id)))
    overdue = db.scalar(select(func.count()).select_from(MedicationAdministration)
                        .join(Encounter, MedicationAdministration.encounter_id == Encounter.id)
                        .where(Encounter.hospital_id == hid, Encounter.ended_at.is_(None),
                               MedicationAdministration.status == "due",
                               MedicationAdministration.scheduled_at < ctx.now - OVERDUE_AFTER)) or 0
    latest: dict[int, Handover] = {}
    for h in db.scalars(select(Handover).where(Handover.hospital_id == hid).order_by(Handover.id)):
        latest[h.ward_id] = h
    red = sum(1 for h in latest.values() for i in h.items if any(f["severity"] == "high" for f in i["flags"]))
    steps = _open_tasks(db, hid, "pharmacy", "transport")
    cleaning = _bed_counts(db, hid).get("cleaning", 0)
    return {
        "kpis": [
            kpi("Overdue doses", overdue, "/nurse", note="more than 60 min late", warn=overdue > 0, alert=overdue > 10),
            kpi("Red-flag patients", red, "/nurse", note="from the latest handovers" if latest else "generate a handover",
                warn=red > 0),
            kpi("Handovers to acknowledge", len(to_ack), "/nurse", warn=len(to_ack) > 0),
            kpi("Discharge steps open", steps, "/discharge", note="pharmacy and transport"),
        ],
        "todo": _clean([todo("Acknowledge incoming handovers (open every red-flag patient)", len(to_ack), "/nurse", "high"),
                        todo("Give or chart overdue doses", overdue, "/nurse", "high"),
                        todo("Check red-flag patients (early-warning score, abnormal results)", red, "/nurse", "high"),
                        todo("Confirm your handover drafts before shift end", len(drafts), "/nurse"),
                        todo("Finish pharmacy and transport steps for discharges", steps, "/discharge"),
                        todo("Beds waiting for cleaning", cleaning, "/beds", "info")]),
        "lists": [{"title": "Handovers waiting for you",
                   "rows": [{"text": f"Ward handover · {h.shift_from} → {h.shift_to}",
                             "note": f"{len(h.items)} patients", "link": "/nurse"} for h in to_ack[:6]]}],
    }


def bed_manager(db: Session, ctx: HospitalContext, user: User, overview: dict[str, Any]) -> dict[str, Any]:
    k, hid = overview["kpis"], ctx.hospital.id
    beds = _bed_counts(db, hid)
    plans = _proposed_plans(db, hid)
    cleaning_tasks = _open_tasks(db, hid, "cleaning")
    longest = round(k["ed_longest_bed_wait_minutes"] or 0)
    return {
        "kpis": [
            kpi("Free beds", beds.get("free", 0), "/beds", note=f"{beds.get('cleaning', 0)} being cleaned"),
            kpi("ED waiting for a bed", k["ed_waiting_for_bed"], "/command", note=f"longest {longest} min",
                warn=k["ed_waiting_for_bed"] > 5, alert=longest > 240),
            kpi("Beds freeing in 4 h", f"~{round(k['beds_freeing_next_4h'])}", "/beds", note="forecast"),
            kpi("Bed plans to approve", plans, "/command", warn=plans > 0),
        ],
        "todo": _clean([todo("Approve, edit or reject proposed bed plans", plans, "/command", "high"),
                        todo("ED patients waiting for a ward bed", k["ed_waiting_for_bed"], "/command",
                             "high" if longest > 240 else "medium"),
                        todo("Cleaning tasks still open", cleaning_tasks, "/beds")]),
        "lists": [{"title": "Occupancy by ward",
                   "rows": [{"text": w["ward"], "note": f"{w['pct']}% of {w['beds']} beds", "link": "/beds"}
                            for w in sorted(overview["charts"]["occupancy_by_ward"], key=lambda w: -w["pct"])[:6]]}],
    }


def medical_superintendent(db: Session, ctx: HospitalContext, user: User, overview: dict[str, Any]) -> dict[str, Any]:
    k = overview["kpis"]
    pb = k["pending_breakdown"]
    return {
        "kpis": [
            kpi("Approvals waiting", k["pending_approvals"], "/command",
                note=f"{pb['plans']} plans · {pb['reports']} reports · {pb['handovers']} handovers", warn=k["pending_approvals"] > 0),
            kpi("Staff absent now", k["staff_absent_now"], "/staffing", note=f"{k['wards_over_nurse_ratio']} wards over ratio",
                warn=k["wards_over_nurse_ratio"] > 0),
            kpi("ED door to doctor", k["ed_door_to_doctor_median_minutes"] if k.get("ed_door_to_doctor_median_minutes") is not None else "—",
                "/command", unit=" min" if k.get("ed_door_to_doctor_median_minutes") is not None else "", note="median today"),
            kpi("Left without being seen", k["ed_lwbs_today"], "/reports", note=f"of {k['ed_arrivals_today']} ED arrivals",
                warn=k["ed_lwbs_today"] > 0),
        ],
        "todo": _clean([todo("Decide on proposed plans", pb["plans"], "/command", "high"),
                        todo("Review and submit daily reports", pb["reports"], "/reports"),
                        todo("Wards over the nurse ratio: check staffing", k["wards_over_nurse_ratio"], "/staffing", "high"),
                        todo("Staff absent this shift", k["staff_absent_now"], "/staffing", "info")]),
        "lists": [{"title": "Alerts", "rows": [{"text": a["text"], "note": a["severity"], "link": a["link"]}
                                               for a in overview["alerts"][:6]]}],
    }


def cmho(db: Session, ctx: HospitalContext, user: User, overview: dict[str, Any]) -> dict[str, Any]:
    from backend.services import district

    d = district.overview(db, ctx)
    t = d["totals"]
    return {
        "kpis": [
            kpi("Free beds in district", t["beds_free"], "/district", note=f"{t['facilities']} facilities"),
            kpi("Free ICU beds", t["icu_free"], "/district", warn=t["icu_free"] < 5, alert=t["icu_free"] == 0),
            kpi("High ED load", t["high_ed_load"], "/district", note="facilities", warn=t["high_ed_load"] > 0),
            kpi("Disease surge alerts", len(d["alerts"]), "/district", alert=len(d["alerts"]) > 0),
        ],
        "todo": _clean([todo("Disease surge: consider an IDSP rapid response team visit", len(d["alerts"]), "/district", "high"),
                        todo("Facilities with high emergency load", t["high_ed_load"], "/district")]),
        "lists": [{"title": "Surge alerts", "rows": [{"text": a["text"], "note": a["disease"], "link": "/district"}
                                                     for a in d["alerts"][:6]]},
                  {"title": "ICU beds by facility",
                   "rows": [{"text": f["name"].replace(" (synthetic)", ""), "note": f"{f['icu_free']}/{f['icu_total']} ICU free",
                             "link": "/district"} for f in d["facilities"] if f["icu_total"]][:8]}],
    }


def admin(db: Session, ctx: HospitalContext | None, user: User, overview: dict[str, Any] | None) -> dict[str, Any]:
    now = datetime.now(UTC)
    staff = list(db.scalars(select(User).where(User.role != "patient")))
    sec = {s.user_id: s for s in db.scalars(select(UserSecurity))}
    active = [u for u in staff if u.is_active]
    waiting = [u for u in active if sec.get(u.id) and sec[u.id].must_change_password]
    def is_locked(u: User) -> bool:
        until = sec[u.id].locked_until if u.id in sec else None
        return until is not None and as_utc(until) > now

    locked = [u for u in active if is_locked(u)]
    errors = db.scalar(select(func.count()).select_from(AgentTrace).where(
        AgentTrace.status == "error", AgentTrace.started_at >= now - timedelta(hours=24))) or 0
    evals = None
    try:
        evals = json.loads(EVAL_RESULTS.read_text())
    except (OSError, ValueError):
        pass
    return {
        "kpis": [
            kpi("Active accounts", len(active), "/admin", note=f"{len(staff) - len(active)} deactivated"),
            kpi("Waiting for first sign-in", len(waiting), "/admin", warn=len(waiting) > 0),
            kpi("Locked accounts", len(locked), "/admin", alert=len(locked) > 0),
            kpi("AI evaluations", f"{evals['passed']}/{evals['total']}" if evals else "—", "/harness",
                note=f"{errors} AI errors in 24 h", warn=bool(evals and evals["passed"] < evals["total"]) or errors > 0),
        ],
        "todo": _clean([todo("Unlock or reset locked accounts", len(locked), "/admin", "high"),
                        todo("Staff who have not signed in yet: hand over their one-time password", len(waiting), "/admin"),
                        todo("AI runs that ended in an error", errors, "/harness")]),
        "lists": [{"title": "Waiting for first sign-in",
                   "rows": [{"text": u.full_name, "note": u.email, "link": "/admin"} for u in waiting[:6]]}],
    }


BUILDERS = {"doctor": doctor, "nurse": nurse, "bed_manager": bed_manager, "medical_superintendent": medical_superintendent,
            "cmho": cmho, "admin": admin}


def dashboard(db: Session, user: User) -> dict[str, Any]:
    from backend.services import command

    try:
        ctx = resolve_hospital(db, None)
    except NotFound:
        ctx = None
    role_out: dict[str, Any] = {"kpis": [], "todo": [], "lists": []}
    if ctx is None:
        common_out: dict[str, Any] = {"hospital": "", "as_of": None, "kpis": [], "alerts": [], "notifications": [],
                                      "empty": "No hospital data yet."}
        if user.role == "admin":
            role_out = admin(db, None, user, None)
    else:
        overview = command.overview(db, ctx)
        common_out = common(db, ctx, user, overview)
        build = BUILDERS.get(user.role)
        if build is not None:
            role_out = build(db, ctx, user, overview)
    return {"common": common_out, "role": {"role": user.role, "title": TITLES.get(user.role, "My work"), **role_out}}


__all__ = ["dashboard"]
