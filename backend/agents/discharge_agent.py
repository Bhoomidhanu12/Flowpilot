"""Discharge agent: tomorrow's likely discharges, and the parallel discharge checklist.

Prediction reuses the bed agent's length-of-stay model: for a patient without a
discharge order, P(fit by the end of tomorrow's ward round | not fit at the last
round). A patient whose order is signed but who is still here (an overnight
hold) counts as near-certain. It is a planning aid: only a doctor signs a
discharge order.

When an order is signed, four steps start at once instead of one after another:
discharge summary (doctor), pharmacy (medicines to take home), billing /
PM-JAY clearance, and transport home.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Any

from backend.agents.bed_agent import DEFAULT_LOS_PRIOR, IST, LOS_PRIORS, known_unfit_since, p_fit_by

STEPS = [
    {"key": "summary", "label": "Discharge summary", "role": "doctor", "task_type": None},
    {"key": "pharmacy", "label": "Pharmacy: take-home medicines", "role": "nurse", "task_type": "pharmacy"},
    {"key": "billing", "label": "Billing / PM-JAY clearance", "role": "bed_manager", "task_type": "billing"},
    {"key": "transport", "label": "Transport home", "role": "nurse", "task_type": "transport"},
]
STEP_KEYS = [s["key"] for s in STEPS]
PARALLEL_MINUTES = {"summary": 40, "pharmacy": 45, "billing": 30, "transport": 60}


@dataclass
class InpatientContext:
    encounter_id: int
    bed_number: str
    ward_id: int
    ward_name: str
    ward_type: str
    patient_name: str
    admitted_at: datetime
    discharge_ordered: bool


def pmjay_check(patient_id: int, abha_id: str | None) -> dict[str, Any]:
    """MOCK PM-JAY beneficiary check (deterministic). No real NHA/BIS call is made."""
    eligible = bool(abha_id) and int(hashlib.sha256(str(patient_id).encode()).hexdigest(), 16) % 10 < 6
    if eligible:
        return {"scheme": "PM-JAY", "eligible": True, "mock": True,
                "detail": "PM-JAY beneficiary (mock check): billing submits the claim for the treatment package; "
                          "no payment from the patient."}
    return {"scheme": None, "eligible": False, "mock": True,
            "detail": "Not found in PM-JAY (mock check): government-ward clearance only, no charges."}


def transport_plan(ward_type: str) -> str:
    if ward_type == "obstetrics":
        return "Free drop-back home under JSSK (mock): book the 102 vehicle."
    return "Family transport; arrange a wheelchair to the gate. Offer 108/102 drop-back if eligible."


class DischargeAgent:
    name = "discharge_agent"

    def forecast_tomorrow(self, patients: list[InpatientContext], now: datetime) -> dict[str, Any]:
        local = now.astimezone(IST)
        tomorrow = local.date() + timedelta(days=1)
        round_end = datetime.combine(tomorrow, time(12, 30), tzinfo=IST)
        wards: dict[int, dict[str, Any]] = {}
        for p in patients:
            w = wards.setdefault(p.ward_id, {"ward_id": p.ward_id, "ward": p.ward_name, "expected": 0.0,
                                             "likely": [], "beds_total_occupied": 0})
            w["beds_total_occupied"] += 1
            if p.discharge_ordered:
                prob, basis = 0.95, "discharge order already signed"
            else:
                known = max(known_unfit_since(now), p.admitted_at)
                elapsed_known = (known - p.admitted_at).total_seconds() / 86400
                by = (round_end - p.admitted_at).total_seconds() / 86400
                prob = p_fit_by(elapsed_known, by, p.ward_type)
                med, _ = LOS_PRIORS.get(p.ward_type.lower(), DEFAULT_LOS_PRIOR)
                stay = (now - p.admitted_at).total_seconds() / 86400
                basis = f"day {int(stay) + 1} of a typical {med:g}-day {p.ward_type} stay"
            w["expected"] += prob
            if prob >= 0.4:
                w["likely"].append({"encounter_id": p.encounter_id, "bed_number": p.bed_number,
                                    "patient": p.patient_name, "probability": round(prob, 2), "basis": basis})
        out = []
        for w in wards.values():
            w["expected"] = round(w["expected"], 1)
            w["likely"].sort(key=lambda x: -x["probability"])
            out.append(w)
        out.sort(key=lambda w: w["ward"])
        return {"date": tomorrow.isoformat(), "wards": out,
                "total_expected": round(sum(w["expected"] for w in out), 1),
                "note": "Planning aid only. A doctor decides and signs each discharge."}

    def checklist(self, *, patient_id: int, abha_id: str | None, ward_type: str, now: datetime) -> list[dict[str, Any]]:
        pmjay = pmjay_check(patient_id, abha_id)
        details = {"summary": "Draft from the clinical record; the doctor edits and signs.",
                   "pharmacy": "Prepare and counsel take-home medicines.",
                   "billing": pmjay["detail"], "transport": transport_plan(ward_type)}
        return [{"key": s["key"], "label": s["label"], "role": s["role"], "status": "in_progress",
                 "started_at": now.isoformat(), "done_at": None, "task_id": None, "detail": details[s["key"]],
                 **({"pmjay": pmjay} if s["key"] == "billing" else {})} for s in STEPS]

    @staticmethod
    def progress(items: list[dict[str, Any]]) -> dict[str, Any]:
        """Works for agent checklists and for simulator checklists ({item, done})."""
        norm = []
        for i in items:
            if "key" in i:
                norm.append({**i, "done": i.get("status") == "done"})
            else:  # simulator format
                key = {"discharge_summary": "summary", "pharmacy_tto": "pharmacy",
                       "billing_clearance": "billing", "family_informed": "transport"}.get(i.get("item"), i.get("item"))
                label = next((s["label"] for s in STEPS if s["key"] == key), str(key))
                norm.append({"key": key, "label": label, "done": bool(i.get("done")),
                             "status": "done" if i.get("done") else "in_progress", "done_at": i.get("at")})
        done = sum(1 for i in norm if i["done"])
        return {"done": done, "total": len(norm), "pct": round(100 * done / len(norm)) if norm else 0, "items": norm}

    @staticmethod
    def expected_ready(now: datetime) -> datetime:
        """All steps in parallel: ready when the slowest typical step finishes."""
        return now + timedelta(minutes=max(PARALLEL_MINUTES.values()))


discharge_agent = DischargeAgent()
