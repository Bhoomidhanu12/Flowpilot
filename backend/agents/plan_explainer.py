"""Explain plans in plain English or Hindi without changing any numbers.

The LLM receives a compact FACTS object built from the optimiser's output and
must return four sections: situation, recommendation, trade-offs, risks. Every
number in its text is checked against the numbers in FACTS (plus unit
conversions such as minutes to hours). Any unknown number, malformed JSON, or
an unavailable LLM falls back to deterministic templates in the same language.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from pydantic import BaseModel, Field

from backend.agents import prompts
from backend.harness.guardrails import allowed_numbers, check_numbers
from backend.harness.router import LLMUnavailable, call_llm
from backend.harness.run import complete_json
from backend.harness.trace import trace

log = logging.getLogger(__name__)
SECTIONS = ("situation", "recommendation", "tradeoffs", "risks", "actions")
RECHECK_MINUTES = 60
LANGUAGES = ("en", "hi")

SYSTEM_PROMPT = prompts.PLANNING_EXPLAINER + """

Use ONLY numbers that appear in FACTS (the optimiser's output); "on_approval" lists exactly what approval creates,
and "recheck_minutes" is the re-check interval. No markdown.
Reply with JSON only, one key per section:
{"situation": "...", "recommendation": "...", "tradeoffs": "...", "risks": "...", "actions": "..."}
"""

LANGUAGE_INSTRUCTION = {
    "en": "Write in simple English.",
    "hi": "Write in simple Hindi (Devanagari script). Keep ward names and bed numbers as given.",
}


# ------------------------------------------------------------------ facts
def plan_facts(plan_set: dict[str, Any]) -> dict[str, Any]:
    s = plan_set["situation"]
    return {
        "situation": {k: s.get(k) for k in (
            "patients_waiting_for_bed", "hypothetical_patients", "high_priority_waiting",
            "isolation_needed", "free_beds", "beds_being_cleaned", "beds_with_discharge_expected",
            "ed_doctors_on_shift", "ed_doctors_rostered", "ed_waiting_for_doctor",
            "wards_over_nurse_ratio", "notes")},
        "recommended_option": plan_set["recommended_option"],
        "recheck_minutes": RECHECK_MINUTES,
        "options": [{
            "id": o["id"], "title": o["title"],
            "actions": [l["description"] for l in o["levers"]],
            "on_approval": approval_actions(o),
            "scores": {k: o["scores"][k] for k in (
                "expected_wait_minutes", "high_priority_wait_minutes", "placed",
                "placed_within_1h", "unplaced", "overflow_placements", "max_ward_load_pct",
                "wards_over_nurse_ratio", "ed_patients_per_doctor", "extra_staff_called",
                "nurse_moves")},
        } for o in plan_set["options"]],
    }


def approval_actions(option: dict[str, Any]) -> dict[str, int]:
    """What approving this option creates (mirrors services.plans.approve)."""
    real = [a for a in option["assignments"] if not a["hypothetical"]]
    out = {"bed_moves": len(real), "beds_reserved_now": sum(a["slot_kind"] == "free" for a in real),
           "pharmacy_and_billing_tasks": 0, "lounge_tasks": 0, "staffing_notifications": 0}
    for lever in option["levers"]:
        n = len(lever["details"].get("bed_slot_keys", []))
        if lever["kind"] == "fast_track":
            out["pharmacy_and_billing_tasks"] += 2 * n
        elif lever["kind"] == "discharge_lounge":
            out["lounge_tasks"] += 2 * n
        elif lever["kind"] in ("move_nurse", "call_in"):
            out["staffing_notifications"] += 1
    return out


# -------------------------------------------------------------- templates
TITLES_HI = {
    "Assign available beds now": "उपलब्ध बेड अभी आवंटित करें",
    "Fast-track today's discharges": "आज के डिस्चार्ज तेज़ी से पूरे करें",
    "Open the discharge lounge": "डिस्चार्ज लाउंज खोलें",
    "Move a nurse to the busiest ward": "एक नर्स को सबसे व्यस्त वार्ड में भेजें",
    "Call in on-call staff": "ऑन-कॉल स्टाफ़ को बुलाएँ",
}


REASONS_HI = {
    "ward is at its nurse-to-patient limit": "वार्ड नर्स-मरीज़ अनुपात की सीमा पर है",
    "suitable beds went to higher-priority patients": "उपयुक्त बेड अधिक प्राथमिकता वाले मरीज़ों को दिए गए",
    "no suitable bed free or expected within 8 h": "8 घंटे में कोई उपयुक्त बेड खाली नहीं",
    "no isolation bed in a suitable ward": "उपयुक्त वार्ड में आइसोलेशन बेड नहीं",
}


def localize_option(option: dict[str, Any]) -> dict[str, Any]:
    """Add Hindi display strings next to the English ones (numbers untouched)."""
    return {
        **option,
        "title_hi": _title(option, "hi"),
        "levers": [{**l, "description_hi": _lever_text(l, "hi"),
                    "title_hi": TITLES_HI.get(l["title"], l["title"])} for l in option["levers"]],
        "unassigned": [{**u, "reason_hi": REASONS_HI.get(u["reason"], u["reason"])}
                       for u in option["unassigned"]],
    }


def note_text(n: Any, lang: str) -> str:
    return n.get(lang) or n.get("en", "") if isinstance(n, dict) else str(n)


def option_title(option: dict[str, Any], lang: str) -> str:
    return _title(option, lang)


def _title(option: dict[str, Any], lang: str) -> str:
    if lang == "en":
        return option["title"]
    return " + ".join(TITLES_HI.get(t.strip(), t.strip()) for t in option["title"].split("+"))


def _lever_text(lever: dict[str, Any], lang: str) -> str:
    if lang == "en":
        return lever["description"]
    d = lever["details"]
    kind = lever["kind"]
    if kind == "fast_track":
        return (f"{len(d['bed_slot_keys'])} डिस्चार्ज-ऑर्डर वाले मरीज़ों के लिए फ़ार्मेसी, बिलिंग और "
                "डिस्चार्ज सारांश को प्राथमिकता दें, ताकि उनके बेड जल्दी खाली हों")
    if kind == "discharge_lounge":
        return (f"{len(d['bed_slot_keys'])} डिस्चार्ज हो चुके मरीज़ों को लाउंज में भेजें; "
                "उनके बेड तुरंत साफ़ किए जा सकेंगे")
    if kind == "move_nurse":
        return f"इस शिफ़्ट के लिए {d['from_ward']} से एक नर्स को {d['to_ward']} में भेजें"
    if kind == "call_in":
        parts = []
        if d.get("nurse_ward"):
            parts.append(f"{d['nurse_ward']} के लिए एक ऑन-कॉल नर्स")
        if d.get("doctors"):
            parts.append(f"{d['doctors']} ऑन-कॉल ED डॉक्टर")
        return "बुलाएँ: " + " और ".join(parts) + " (लगभग 60 मिनट में पहुँचेंगे)"
    return lever["description"]


def template_explanation(plan_set: dict[str, Any], option_id: str, lang: str) -> dict[str, str]:
    s = plan_set["situation"]
    options = {o["id"]: o for o in plan_set["options"]}
    o = options[option_id]
    sc = o["scores"]
    hi = lang == "hi"
    doctors = (f"{s['ed_doctors_on_shift']} of {s['ed_doctors_rostered']}"
               if s.get("ed_doctors_on_shift") is not None else "unknown")

    if hi:
        situation = (f"{s['patients_waiting_for_bed']} मरीज़ बेड का इंतज़ार कर रहे हैं "
                     f"({s['high_priority_waiting']} उच्च प्राथमिकता, ट्रायेज 1–2)। अभी {s['free_beds']} बेड "
                     f"खाली हैं, {s['beds_being_cleaned']} की सफ़ाई चल रही है और अगले 8 घंटों में लगभग "
                     f"{s['beds_with_discharge_expected']} और बेड खाली होने की उम्मीद है।")
        if s.get("ed_doctors_on_shift") is not None:
            situation += (f" ड्यूटी पर ED डॉक्टर: {s['ed_doctors_on_shift']} (कुल {s['ed_doctors_rostered']} में से); "
                          f"{s['ed_waiting_for_doctor']} मरीज़ डॉक्टर को दिखाने का इंतज़ार कर रहे हैं।")
    else:
        situation = (f"{s['patients_waiting_for_bed']} patients are waiting for a bed "
                     f"({s['high_priority_waiting']} high-priority, triage 1–2). {s['free_beds']} beds are "
                     f"free now, {s['beds_being_cleaned']} are being cleaned and about "
                     f"{s['beds_with_discharge_expected']} more are expected to free within 8 hours.")
        if s.get("ed_doctors_on_shift") is not None:
            situation += (f" ED doctors on shift: {doctors} rostered; "
                          f"{s['ed_waiting_for_doctor']} patients are waiting to see a doctor.")

    for n in s.get("notes", []):
        situation += " " + note_text(n, lang)

    actions = "; ".join(_lever_text(l, lang) for l in o["levers"])
    if hi:
        recommendation = (f"विकल्प {o['id']}: {_title(o, lang)}।" + (f" {actions}।" if actions else "") +
                          f" औसत अनुमानित इंतज़ार {sc['expected_wait_minutes']} मिनट (उच्च प्राथमिकता वाले "
                          f"मरीज़ों के लिए {sc['high_priority_wait_minutes']} मिनट); {sc['placed']} मरीज़ों को "
                          f"बेड मिलेगा, {sc['unplaced']} इंतज़ार में रहेंगे।")
    else:
        recommendation = (f"Option {o['id']}: {o['title']}." + (f" {actions}." if actions else "") +
                          f" Average expected wait {sc['expected_wait_minutes']} min "
                          f"({sc['high_priority_wait_minutes']} min for high-priority patients); "
                          f"{sc['placed']} patients get a bed, {sc['unplaced']} remain waiting.")

    others = []
    for other in plan_set["options"]:
        if other["id"] == option_id:
            continue
        osc = other["scores"]
        if hi:
            others.append(f"विकल्प {other['id']} ({_title(other, lang)}): औसत इंतज़ार {osc['expected_wait_minutes']} "
                          f"मिनट, उच्च प्राथमिकता {osc['high_priority_wait_minutes']} मिनट, "
                          f"{osc['unplaced']} मरीज़ अब भी इंतज़ार में, अतिरिक्त स्टाफ़ {osc['extra_staff_called']}।")
        else:
            others.append(f"Option {other['id']} ({other['title']}): average wait {osc['expected_wait_minutes']} min, "
                          f"high-priority {osc['high_priority_wait_minutes']} min, {osc['unplaced']} still "
                          f"waiting, {osc['extra_staff_called']} extra staff called.")
    tradeoffs = " ".join(others)

    risks = []
    if any(a["slot_kind"] == "discharge" for a in o["assignments"]):
        risks.append("कुछ बेड पूर्वानुमान पर आधारित हैं और देर से खाली हो सकते हैं।" if hi else
                     "Some beds are forecast to free and may free late.")
    for w in s.get("wards_over_nurse_ratio", []):
        risks.append(f"{w['ward']} में नर्स-मरीज़ अनुपात सीमा से ऊपर है ({w['load_pct']}%)।" if hi else
                     f"{w['ward']} is over its nurse-to-patient ratio ({w['load_pct']}%).")
    if sc["overflow_placements"]:
        risks.append(f"{sc['overflow_placements']} मरीज़ों को साथी वार्ड (ओवरफ़्लो) में रखा गया है।" if hi else
                     f"{sc['overflow_placements']} patients are placed in a partner (overflow) ward.")
    if s.get("hypothetical_patients"):
        risks.append(f"इसमें {s['hypothetical_patients']} काल्पनिक मरीज़ शामिल हैं; यह 'क्या-अगर' योजना है।" if hi else
                     f"Includes {s['hypothetical_patients']} hypothetical patients: this is a what-if plan.")
    risks.append(f"{RECHECK_MINUTES} मिनट में दोबारा जाँचें, या पहले अगर कोई उच्च-प्राथमिकता मरीज़ आए या कोई बेड देर से खाली हो।"
                 if hi else f"Re-check in {RECHECK_MINUTES} minutes, or sooner if a high-priority patient arrives "
                 "or a forecast bed frees late.")
    risks.append("ट्रायेज और डिस्चार्ज के फ़ैसले डॉक्टर और नर्स ही लेंगे; योजना मंज़ूरी के बाद ही लागू होगी।" if hi else
                 "Triage and discharge decisions stay with doctors and nurses; nothing happens until a manager approves.")
    act = approval_actions(o)
    if hi:
        parts = [f"{act['bed_moves']} मरीज़ों के लिए बेड पर ले जाने के काम ({act['beds_reserved_now']} बेड अभी आरक्षित)"]
        if act["pharmacy_and_billing_tasks"]:
            parts.append(f"फ़ार्मेसी और बिलिंग के {act['pharmacy_and_billing_tasks']} काम")
        if act["lounge_tasks"]:
            parts.append(f"लाउंज में ले जाने और सफ़ाई के {act['lounge_tasks']} काम")
        if act["staffing_notifications"]:
            parts.append(f"स्टाफ़ बदलाव की {act['staffing_notifications']} सूचना")
        actions = "मंज़ूरी पर: " + "; ".join(parts) + "; वार्ड नर्सों और बेड मैनेजर को सूचना, और ऑडिट लॉग।"
    else:
        parts = [f"{act['bed_moves']} transfer tasks to beds ({act['beds_reserved_now']} beds reserved now)"]
        if act["pharmacy_and_billing_tasks"]:
            parts.append(f"{act['pharmacy_and_billing_tasks']} pharmacy and billing tasks")
        if act["lounge_tasks"]:
            parts.append(f"{act['lounge_tasks']} lounge move and cleaning tasks")
        if act["staffing_notifications"]:
            parts.append(f"{act['staffing_notifications']} staffing notification(s)")
        actions = "On approval: " + "; ".join(parts) + "; notifications to ward nurses and the bed manager; audit log entry."
    return {"situation": situation, "recommendation": recommendation,
            "tradeoffs": tradeoffs, "risks": " ".join(risks), "actions": actions, "source": "template"}


# -------------------------------------------------------------- explainer
class PlanExplainer:
    def __init__(self, llm: Any | None = None) -> None:
        self.llm = llm

    async def explain(self, plan_set: dict[str, Any], option_id: str, lang: str = "en") -> dict[str, Any]:
        if lang not in LANGUAGES:
            lang = "en"
        async with trace("plan_explainer", input={"option": option_id, "lang": lang}) as t:
            out = await self._explain(plan_set, option_id, lang)
            t.finish(output=out.get("situation"), source=out.get("source", "template"),
                     status="fallback" if out.get("llm_note") else "ok")
            return out

    async def _explain(self, plan_set: dict[str, Any], option_id: str, lang: str) -> dict[str, Any]:
        fallback = template_explanation(plan_set, option_id, lang)
        llm = self.llm or call_llm()
        if not llm.enabled:
            return fallback
        facts = plan_facts(plan_set)
        facts["explain_option"] = option_id
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT + LANGUAGE_INSTRUCTION[lang]},
            {"role": "user", "content": "FACTS:\n" + json.dumps(facts, ensure_ascii=False) +
             f"\n\nExplain option {option_id}. Compare it with the other options in 'tradeoffs'."},
        ]
        try:
            parsed, _ = await complete_json(llm, messages, Explanation, temperature=0.2)
        except LLMUnavailable as exc:
            log.warning("plan explainer LLM unavailable: %s", exc)
            return fallback
        except ValueError:
            return {**fallback, "llm_note": "LLM reply was not the expected JSON"}
        sections = {k: str(getattr(parsed, k)).strip() for k in SECTIONS}
        guard = check_numbers(" ".join(sections.values()), allowed_numbers(facts), "plan_explainer")
        if guard:
            return {**fallback, "llm_note": f"LLM reply used numbers not in the plan ({', '.join(guard.labels)}); "
                                            "showing the template instead"}
        return {**sections, "source": "llm" if llm.last_source == "live" else "llm_recording"}


class Explanation(BaseModel):
    situation: str = Field(min_length=1)
    recommendation: str = Field(min_length=1)
    tradeoffs: str = Field(min_length=1)
    risks: str = Field(min_length=1)
    actions: str = Field(min_length=1)


def _parse_sections(text: str) -> dict[str, str] | None:
    match = re.search(r"\{.*\}", text or "", re.S)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except ValueError:
        return None
    if not all(isinstance(data.get(k), str) and data[k].strip() for k in SECTIONS):
        return None
    return {k: data[k].strip() for k in SECTIONS}
