"""Handover agent: SBAR summaries and safety flags for nurse shift handover.

Flags are deterministic and explainable:
* NEWS2 (Royal College of Physicians, 2017) from the latest vitals, with its
  standard risk bands and observation-frequency guidance;
* 12-hour trends: rising temperature/heart rate/respiratory rate, falling SpO2
  or systolic BP;
* doses scheduled >60 min ago and not charted; tests pending >6 h; abnormal
  results not acknowledged; no vitals for >8 h.

The text is template-generated from those facts, so every number in it comes
from the record. Recommendations restate ward protocol; clinical decisions stay
with the nurse and doctor.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from backend.agents import prompts
from backend.agents.bed_agent import IST

OVERDUE_AFTER = timedelta(minutes=60)
PENDING_AFTER = timedelta(hours=6)
VITALS_GAP = timedelta(hours=8)
TREND_WINDOW = timedelta(hours=12)
# Trends only flag when the latest value has moved towards abnormal, to avoid alert fatigue.


@dataclass
class Dose:
    drug: str
    dose: str
    route: str
    frequency: str
    scheduled_at: datetime
    status: str


@dataclass
class Lab:
    test: str
    status: str
    ordered_at: datetime
    result_text: str | None
    abnormal: bool
    acknowledged: bool


@dataclass
class PatientCare:
    encounter_id: int
    bed_number: str
    ward_name: str
    patient_name: str
    age: int | None
    sex: str | None
    admitted_at: datetime
    reason: str | None
    vitals: list[tuple[datetime, dict[str, Any]]]
    active_medicines: list[str]
    doses: list[Dose]
    labs: list[Lab]
    notes: list[str]
    precaution: str | None = None
    discharge: dict[str, Any] | None = None  # {"done": 2, "total": 4}
    morse_fall_score: int | None = None
    braden_score: int | None = None
    risk_assessed: bool = False


@dataclass
class Flag:
    severity: str  # high | medium | info
    kind: str  # news2 | trend | overdue_medicine | pending_test | abnormal_result | no_vitals | discharge |
    #            isolation | fall_risk | pressure_risk | family | missing_data
    text: str


@dataclass
class PatientHandover:
    encounter_id: int
    bed_number: str
    patient: str
    news2: int | None
    news2_risk: str | None
    flags: list[Flag] = field(default_factory=list)
    sbar: dict[str, str] = field(default_factory=dict)
    source: str = "template"

    def to_json(self) -> dict[str, Any]:
        return {"encounter_id": self.encounter_id, "bed_number": self.bed_number, "patient": self.patient,
                "news2": self.news2, "news2_risk": self.news2_risk, "source": self.source,
                "flags": [f.__dict__ for f in self.flags], "sbar": self.sbar}


# ---------------------------------------------------------------- NEWS2
def _band(value: float, bands: list[tuple[float, float, int]]) -> int:
    for low, high, score in bands:
        if low <= value <= high:
            return score
    return 0


def news2(v: dict[str, Any]) -> tuple[int, bool]:
    """Total NEWS2 score and whether any single parameter scored 3."""
    parts = [
        _band(v.get("rr", 16), [(0, 8, 3), (9, 11, 1), (12, 20, 0), (21, 24, 2), (25, 99, 3)]),
        _band(v.get("spo2", 97), [(0, 91, 3), (92, 93, 2), (94, 95, 1), (96, 100, 0)]),
        2 if v.get("on_oxygen") else 0,
        _band(v.get("sys_bp", 120), [(0, 90, 3), (91, 100, 2), (101, 110, 1), (111, 219, 0), (220, 400, 3)]),
        _band(v.get("hr", 80), [(0, 40, 3), (41, 50, 1), (51, 90, 0), (91, 110, 1), (111, 130, 2), (131, 300, 3)]),
        0 if v.get("avpu", "A") == "A" else 3,
        _band(v.get("temp_c", 37.0), [(0, 35.0, 3), (35.1, 36.0, 1), (36.1, 38.0, 0), (38.1, 39.0, 1), (39.1, 45, 2)]),
    ]
    return sum(parts), 3 in parts


def news2_risk(score: int, single_three: bool) -> tuple[str, str]:
    """(risk band, response) per RCP NEWS2 guidance."""
    if score >= 7:
        return "high", "emergency response: inform doctor immediately; continuous monitoring"
    if score >= 5:
        return "medium", "urgent review by a doctor; observations at least hourly"
    if single_three:
        return "low-medium", "urgent ward-based review; observations at least hourly"
    if score >= 1:
        return "low", "observations every 4-6 hours"
    return "low", "observations every 12 hours"


def _fmt_time(t: datetime) -> str:
    return t.astimezone(IST).strftime("%H:%M")


def _ago(now: datetime, t: datetime) -> str:
    minutes = max(0, int((now - t).total_seconds() // 60))
    return f"{minutes // 60}h {minutes % 60:02d}m" if minutes >= 60 else f"{minutes} min"


def vitals_line(v: dict[str, Any]) -> str:
    return (f"T {v.get('temp_c')} °C, HR {v.get('hr')}, RR {v.get('rr')}, BP {v.get('sys_bp')}/{v.get('dia_bp')}, "
            f"SpO2 {v.get('spo2')}% {'on O2' if v.get('on_oxygen') else 'on air'}, "
            f"{'alert' if v.get('avpu', 'A') == 'A' else 'not fully alert (' + str(v.get('avpu')) + ')'}")


# ------------------------------------------------------------ the agent
class HandoverAgent:
    name = "handover_agent"

    def patient(self, p: PatientCare, now: datetime) -> PatientHandover:
        flags: list[Flag] = []
        vitals = sorted(p.vitals, key=lambda x: x[0])
        score = risk = None
        response = None
        if vitals:
            at, latest = vitals[-1]
            score, three = news2(latest)
            risk, response = news2_risk(score, three)
            if risk == "high":
                flags.append(Flag("high", "news2", f"NEWS2 {score} (high risk): {response}"))
            elif risk in ("medium", "low-medium"):
                flags.append(Flag("high" if risk == "medium" else "medium", "news2",
                                  f"NEWS2 {score} ({risk} risk): {response}"))
            if now - at > VITALS_GAP:
                flags.append(Flag("medium", "no_vitals", f"No vitals recorded for {_ago(now, at)}"))
            flags += self._trends(vitals, now)
        else:
            flags.append(Flag("medium", "no_vitals", "No vitals recorded this admission"))

        for d in sorted(p.doses, key=lambda d: d.scheduled_at):
            if d.status == "due" and now - d.scheduled_at > OVERDUE_AFTER:
                flags.append(Flag("high", "overdue_medicine",
                                  f"{d.drug} {d.dose} {d.route} due {_fmt_time(d.scheduled_at)} not given "
                                  f"({_ago(now, d.scheduled_at)} overdue)"))
        for lab in p.labs:
            if lab.status != "resulted" and now - lab.ordered_at > PENDING_AFTER:
                flags.append(Flag("medium", "pending_test",
                                  f"{lab.test} pending {_ago(now, lab.ordered_at)} (ordered {_fmt_time(lab.ordered_at)})"))
            elif lab.status == "resulted" and lab.abnormal and not lab.acknowledged:
                flags.append(Flag("high", "abnormal_result",
                                  f"Abnormal result not acknowledged: {lab.test}: {lab.result_text}"))
        if p.risk_assessed:
            if p.morse_fall_score is not None and p.morse_fall_score >= 45:
                flags.append(Flag("medium", "fall_risk", f"High fall risk (Morse {p.morse_fall_score})"))
            if p.braden_score is not None and p.braden_score <= 12:
                flags.append(Flag("medium", "pressure_risk", f"High pressure-sore risk (Braden {p.braden_score})"))
            elif p.braden_score is not None and p.braden_score <= 14:
                flags.append(Flag("info", "pressure_risk", f"Moderate pressure-sore risk (Braden {p.braden_score})"))
        else:
            flags.append(Flag("medium", "missing_data", "Fall/pressure-sore risk not assessed"))
        for note in p.notes:
            if re.search(r"\b(family|relative|daughter|son|wife|husband|attendant)\b", note, re.I) and \
                    re.search(r"worried|concern|asked|upset|complain", note, re.I):
                flags.append(Flag("medium", "family", f"Family concern: {note}"))
        if not p.active_medicines:
            flags.append(Flag("info", "missing_data", "No medicine chart recorded"))
        if not p.notes:
            flags.append(Flag("info", "missing_data", "No nursing note this shift"))
        if p.precaution:
            flags.append(Flag("info", "isolation", f"{p.precaution.capitalize()} precautions"))
        if p.discharge:
            flags.append(Flag("info", "discharge",
                              f"Discharge in progress ({p.discharge['done']}/{p.discharge['total']} steps done)"))
        order = {"high": 0, "medium": 1, "info": 2}
        flags.sort(key=lambda f: order[f.severity])

        handover = PatientHandover(p.encounter_id, p.bed_number, p.patient_name, score, risk, flags)
        handover.sbar = self._sbar(p, now, vitals, score, risk, response, flags)
        return handover

    def _trends(self, vitals, now) -> list[Flag]:
        recent = [(t, v) for t, v in vitals if now - t <= TREND_WINDOW]
        if len(recent) < 2:
            return []
        (t0, first), (t1, last) = recent[0], recent[-1]
        span = f"over {_ago(t1, t0)}"
        # (key, change, label, unit, latest value that makes the trend clinically relevant)
        checks = [
            ("temp_c", 1.0, "Temperature rising", "°C", lambda v: v >= 37.8),
            ("hr", 20, "Heart rate rising", "", lambda v: v >= 100),
            ("rr", 5, "Respiratory rate rising", "", lambda v: v >= 21),
            ("spo2", -3, "SpO2 falling", "%", lambda v: v <= 95),
            ("sys_bp", -20, "Systolic BP falling", "", lambda v: v <= 110),
        ]
        flags = []
        for key, threshold, label, unit, relevant in checks:
            a, b = first.get(key), last.get(key)
            if a is None or b is None or not relevant(b):
                continue  # a drift within normal limits is not a handover flag
            delta = b - a
            if (threshold > 0 and delta >= threshold) or (threshold < 0 and delta <= threshold):
                flags.append(Flag("high" if key in ("spo2", "sys_bp") else "medium", "trend",
                                  f"{label}: {a}{unit} → {b}{unit} {span}"))
        return flags

    @staticmethod
    def _sbar(p: PatientCare, now, vitals, score, risk, response, flags) -> dict[str, str]:
        """Compact SBAR (< 80 words): only data from the record; lower-priority detail is trimmed first."""
        day = (now - p.admitted_at).days + 1
        who = f"{p.patient_name} {p.age if p.age is not None else '?'}{(p.sex or '?')[0].upper()}"
        situation = f"{p.bed_number} · {who} · day {day}" + (f" · {p.reason}" if p.reason else "") + "."
        if p.discharge:
            situation += f" Discharge {p.discharge['done']}/{p.discharge['total']}."
        meds = p.active_medicines
        med_text = (", ".join(meds[:2]) + (f" +{len(meds) - 2} more" if len(meds) > 2 else "")) if meds else "no chart"
        background = f"Meds: {med_text}." + (f" {p.precaution.capitalize()} precautions." if p.precaution else "")
        note = p.notes[0] if p.notes else None
        if vitals:
            at, v = vitals[-1]
            assessment = (f"{_fmt_time(at)}: T {v.get('temp_c')}, HR {v.get('hr')}, RR {v.get('rr')}, "
                          f"BP {v.get('sys_bp')}/{v.get('dia_bp')}, SpO2 {v.get('spo2')}%"
                          f"{' O2' if v.get('on_oxygen') else ''}; NEWS2 {score} ({risk}).")
        else:
            assessment = "No vitals recorded."
        worse = [f.text.split(":")[0].lower() for f in flags if f.kind == "trend"]
        if worse:
            assessment += " Worsening: " + ", ".join(worse) + "."
        risks = [f.text for f in flags if f.kind in ("fall_risk", "pressure_risk")]
        if risks:
            assessment += " " + "; ".join(risks) + "."
        missing = [f.text for f in flags if f.kind in ("missing_data", "no_vitals")]
        if missing:
            assessment += " Missing: " + "; ".join(m.lower() for m in missing) + "."
        actions = []
        if response and score is not None and risk not in (None, "low"):
            actions.append(f"NEWS2 {score}: {response.split(';')[0]}")
        actions += [f"Give/chart {f.text.split(' not given')[0]}" for f in flags if f.kind == "overdue_medicine"]
        actions += [f"Inform doctor: {f.text.split(': ', 1)[-1]}" for f in flags if f.kind == "abnormal_result"]
        actions += [f"Chase {f.text.split(' pending')[0]}" for f in flags if f.kind == "pending_test"]
        actions += ["Speak with family" for f in flags if f.kind == "family"][:1]
        actions += ["Repeat vitals now" for f in flags if f.kind == "no_vitals"][:1]
        if not actions:
            actions.append((response or "continue current care plan").capitalize())
        sbar = {"situation": situation, "background": background, "assessment": assessment,
                "recommendation": "; ".join(actions) + "."}
        # Enforce the word limit, dropping the least important detail first.
        while _word_count(sbar) >= MAX_WORDS and len(actions) > 1:
            actions.pop()
            sbar["recommendation"] = "; ".join(actions) + "."
        if note and _word_count(sbar) + len(note.split()) + 2 < MAX_WORDS:
            sbar["background"] += f" Note: “{note}”"
        if _word_count(sbar) >= MAX_WORDS:
            sbar["background"] = f"Meds: {len(meds)} active." + (f" {p.precaution.capitalize()} precautions." if p.precaution else "")
        return sbar

    async def polish(self, handover: PatientHandover, care: PatientCare, llm) -> PatientHandover:
        """Optional LLM rewrite (prompts.HANDOVER). Kept only if < 80 words and every number is from the data."""
        from backend.harness.guardrails import allowed_numbers, check_numbers, check_patient_output
        from backend.harness.run import complete_json

        facts = {"sbar_draft": handover.sbar, "flags": [f.text for f in handover.flags],
                 "vitals": [v for _, v in care.vitals[-3:]], "medicines": care.active_medicines,
                 "notes": care.notes, "news2": handover.news2}
        try:
            data, _ = await complete_json(llm, [
                {"role": "system", "content": prompts.HANDOVER + '\nReply with JSON only: '
                 '{"situation": "", "background": "", "assessment": "", "recommendation": ""}'},
                {"role": "user", "content": json.dumps(facts, ensure_ascii=False, default=str)},
            ], temperature=0.2)
        except Exception:
            return handover
        if not isinstance(data, dict) or not all(isinstance(data.get(k), str) for k in handover.sbar):
            return handover
        candidate = {k: data[k].strip() for k in handover.sbar}
        allowed = allowed_numbers(facts, care.bed_number)
        text = " ".join(candidate.values())
        if _word_count(candidate) >= MAX_WORDS or check_numbers(text, allowed, "handover_agent") \
                or check_patient_output(text, "handover_agent"):
            return handover
        handover.sbar = candidate
        handover.source = "llm"
        return handover


MAX_WORDS = 80


def _word_count(sbar: dict[str, str]) -> int:
    return sum(len(t.split()) for t in sbar.values())


handover_agent = HandoverAgent()
