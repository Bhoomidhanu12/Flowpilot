"""Reporting agent: daily operations report sections and the bilingual executive summary.

Every number is computed here from the database. The LLM (prompts.REPORTING)
only phrases the executive summary; any number in its text that is not in the
computed facts rejects the text and the template bullets are used instead.
The surveillance section is a *draft* in the spirit of IDSP S/P/L forms for the
district surveillance officer to verify; nothing is sent to IHIP.
"""

from __future__ import annotations

import json
import re
from typing import Any, Literal

from pydantic import BaseModel, Field

from backend.agents import prompts
from backend.harness.guardrails import allowed_numbers, check_numbers
from backend.harness.router import LLMUnavailable, call_llm
from backend.harness.run import complete_json
from backend.harness.trace import trace

# syndrome -> (label, Hindi label, IDSP form, OPD keyword pattern, ED complaints)
SYNDROMES: dict[str, tuple[str, str, str, str | None, tuple[str, ...]]] = {
    "fever": ("Fever (up to 7 days)", "बुखार (7 दिन तक)", "S", r"fever|bukhar|बुखार|taap", ("fever", "febrile_dengue_like")),
    "dengue": ("Suspected dengue", "संदिग्ध डेंगू", "P", r"dengue|डेंगू", ("febrile_dengue_like",)),
    "malaria": ("Suspected malaria (fever with chills)", "संदिग्ध मलेरिया (ठंड के साथ बुखार)", "P",
                r"malaria|मलेरिया|chill|kanpkapi|कंपकंपी|thand lag", ()),
    "diarrhoea": ("Acute diarrhoeal disease", "तीव्र दस्त रोग", "S", r"diarrh|loose motion|dast|दस्त", ()),
    "jaundice": ("Acute jaundice", "तीव्र पीलिया", "S", r"jaundice|piliya|पीलिया", ()),
    "tb": ("Cough > 2 weeks (presumptive TB)", "2 हफ़्ते से ज़्यादा खांसी (संभावित टीबी)", "P",
           r"cough.*(week|month)|khansi.*(hafte|mahine)|खांसी.*(हफ़्ते|हफ्ते|महीने)|\btb\b|टीबी", ()),
    "bite": ("Animal / snake bite", "जानवर / सांप का काटना", "S", r"snake|saanp|सांप|dog bite|kutte|कुत्ते", ("poisoning_bite",)),
}
CLUSTER_RATIO, CLUSTER_MIN = 2.0, 5


def surveillance_flags(rows: list[dict[str, Any]]) -> list[str]:
    flags = []
    for r in rows:
        base = r.get("avg_previous_7_days")
        if base is not None and r["count"] >= CLUSTER_MIN and r["count"] >= CLUSTER_RATIO * max(base, 0.5):
            flags.append(r["key"])
        elif base is None and r["key"] == "dengue" and r["count"] >= 15:
            flags.append(r["key"])
    return flags


def _fmt(v: Any, unit: str = "") -> str:
    return "—" if v is None else f"{v:g}{unit}" if isinstance(v, (int, float)) else str(v)


def template_summary(f: dict[str, Any]) -> dict[str, list[str]]:
    c, o, w, s, inc, y = f["census"], f["opd"], f["waits"], f["surveillance"], f["incidents"], f.get("yesterday") or {}

    def delta(now, before, unit=""):
        if now is None or before is None:
            return ""
        d = round(now - before, 1)
        return f" ({'+' if d >= 0 else ''}{d:g}{unit} vs same time yesterday)" if d else " (same as this time yesterday)"

    def delta_hi(now, before, unit=""):
        if now is None or before is None:
            return ""
        d = round(now - before, 1)
        return f" (कल इसी समय से {'+' if d >= 0 else ''}{d:g}{unit})" if d else " (कल इसी समय जितना)"

    flagged = [r for r in s["rows"] if r["key"] in s["flags"]]
    en = [
        f"Census: {c['inpatients']} inpatients; bed occupancy {_fmt(c['occupancy_pct'], '%')}"
        f"{delta(c['occupancy_pct'], y.get('occupancy_pct'), ' pts')}; {c['free_beds']} beds free.",
        f"OPD: {o['total']} visits{delta(o['total'], y.get('opd_total'))}; busiest {o['busiest'] or '—'}; "
        f"median OPD wait {_fmt(w['opd_wait']['median'], ' min')}.",
        f"ED: {w['ed_arrivals']} arrivals; median door-to-doctor {_fmt(w['ed_door_to_doctor']['median'], ' min')}; "
        f"{w['ed_lwbs']} left without being seen ({_fmt(w['ed_lwbs_pct'], '%')}).",
        f"Discharges: {c['discharges_today']}; median order-to-departure {_fmt(w['discharge_order_to_departure']['median'], ' min')}.",
        "Surveillance: " + ", ".join(f"{r['label']} {r['count']}" for r in s["rows"] if r["count"]) + "."
        if any(r["count"] for r in s["rows"]) else "Surveillance: no notifiable syndromes recorded.",
        f"Incidents: {inc['total']} reported ({inc['moderate_or_severe']} moderate or severe).",
    ]
    hi = [
        f"भर्ती मरीज़: {c['inpatients']}; बेड भराव {_fmt(c['occupancy_pct'], '%')}"
        f"{delta_hi(c['occupancy_pct'], y.get('occupancy_pct'))}; {c['free_beds']} बेड खाली।",
        f"OPD: {o['total']} मरीज़{delta_hi(o['total'], y.get('opd_total'))}; सबसे व्यस्त {o['busiest'] or '—'}; "
        f"OPD में औसत (मध्य) इंतज़ार {_fmt(w['opd_wait']['median'], ' मिनट')}।",
        f"इमरजेंसी: {w['ed_arrivals']} मरीज़ आए; डॉक्टर तक मध्य समय {_fmt(w['ed_door_to_doctor']['median'], ' मिनट')}; "
        f"{w['ed_lwbs']} बिना दिखाए चले गए ({_fmt(w['ed_lwbs_pct'], '%')})।",
        f"डिस्चार्ज: {c['discharges_today']}; आदेश से रवानगी तक मध्य समय {_fmt(w['discharge_order_to_departure']['median'], ' मिनट')}।",
        "निगरानी: " + ", ".join(f"{r['label_hi']} {r['count']}" for r in s["rows"] if r["count"]) + "।"
        if any(r["count"] for r in s["rows"]) else "निगरानी: कोई सूचनीय लक्षण-समूह दर्ज नहीं।",
        f"घटनाएँ: {inc['total']} दर्ज ({inc['moderate_or_severe']} मध्यम या गंभीर)।",
    ]
    actions_en, actions_hi = [], []
    if flagged:
        names = ", ".join(r["label"] for r in flagged)
        actions_en.append(f"⚠ Possible cluster: {names}. Verify and consider IDSP/IHIP P-form reporting to the district surveillance unit.")
        actions_hi.append(f"⚠ संभावित क्लस्टर: {', '.join(r['label_hi'] for r in flagged)}। जाँच कर IDSP/IHIP P-फ़ॉर्म रिपोर्टिंग पर विचार करें।")
    if (c["occupancy_pct"] or 0) >= 90:
        actions_en.append("Action: occupancy is high; prioritise morning discharges and the discharge lounge.")
        actions_hi.append("सुझाव: बेड भराव ज़्यादा है; सुबह के डिस्चार्ज और डिस्चार्ज लाउंज को प्राथमिकता दें।")
    if (w["ed_lwbs_pct"] or 0) >= 5:
        actions_en.append("Action: many patients left the ED unseen; consider a fast-track for minor cases.")
        actions_hi.append("सुझाव: कई मरीज़ बिना दिखाए चले गए; हल्के मामलों के लिए फ़ास्ट-ट्रैक पर विचार करें।")
    en, hi = (en + actions_en)[:7], (hi + actions_hi)[:7]
    return {"en": en, "hi": hi}


class ReportingAgent:
    name = "reporting_agent"

    def __init__(self, llm: Any | None = None) -> None:
        self.llm = llm

    async def executive_summary(self, facts: dict[str, Any]) -> dict[str, Any]:
        async with trace("reporting_agent", input={"day": facts.get("day")}) as t:
            out = await self._summary(facts)
            t.finish(output=out.get("en"), source="llm" if out["source"].startswith("llm") else "template",
                     status="fallback" if out.get("llm_note") else "ok")
            return out

    async def _summary(self, facts: dict[str, Any]) -> dict[str, Any]:
        fallback = {**template_summary(facts), "source": "template"}
        llm = self.llm or call_llm()
        if not llm.enabled:
            return fallback
        compact = {k: facts[k] for k in ("census", "opd", "waits", "surveillance", "incidents", "quality", "yesterday")
                   if k in facts}
        try:
            parsed, _ = await complete_json(llm, [
                {"role": "system", "content": prompts.REPORTING + '\nReply with JSON only: {"en": ["bullet", ...], "hi": ["bullet", ...]}'},
                {"role": "user", "content": "METRICS:\n" + json.dumps(compact, ensure_ascii=False, default=str)},
            ], ExecutiveSummary, temperature=0.2)
        except LLMUnavailable:
            return fallback
        except ValueError:
            return {**fallback, "llm_note": "AI summary was not in the expected shape"}
        data = parsed.model_dump()
        allowed = allowed_numbers(compact, ALWAYS_OK)
        guard = check_numbers(" ".join(data["en"] + data["hi"]), allowed, "reporting_agent")
        if guard:
            return {**fallback, "llm_note": f"AI summary used numbers not in the report ({', '.join(guard.labels)}); template shown"}
        return {"en": [str(b) for b in data["en"]], "hi": [str(b) for b in data["hi"]],
                "source": "llm" if llm.last_source == "live" else "llm_recording"}


ALWAYS_OK = {"idsp": "IDSP", "forms": ["S", "P", "L"], "days": 7}

# ----------------------------------------------------------------- incidents
INCIDENT_CATEGORIES = [
    ("fall", r"\bfell\b|\bfall\b|slipped|gir (gaya|gayi|gaye)|गिर (गया|गई|गए)|फिसल"),
    ("medication_error", r"wrong (dose|drug|medicine|patient)|extra dose|missed dose|galat dawa|गलत दवा|दवा गलत|overdose"),
    ("needle_stick", r"needle|sui|सुई|sharps"),
    ("violence", r"assault|attack|abuse|threat|maar|मार|झगड़|jhagda|hathapai|हाथापाई"),
    ("equipment", r"oxygen|ventilator|monitor|machine|equipment|cylinder|kharab|खराब|बंद हो"),
    ("infection_control", r"infection|spill|contaminat|संक्रमण"),
    ("patient_identification", r"wrong patient|identity|id band|पहचान"),
    ("documentation", r"record|file|chart|missing document|register"),
]
SEVERITY_RULES = [
    ("severe", r"died|death|expired|मृत्यु|मौत|cardiac arrest|unconscious|बेहोश"),
    ("moderate", r"fracture|bleed|stitch|icu|हड्डी टूट|खून|टांके|injur|chot lagi|चोट लगी"),
    ("near_miss", r"near miss|caught before|prevented|bach gay|बच गय|stopped before|रोक लिया"),
    ("no_harm", r"no injury|no harm|chot nahi|चोट नहीं|unharmed|ठीक है"),
]
LOCATIONS = r"(medicine ward \((?:male|female)\)|medicine ward|surgery ward|ortho\w* ward|paediatric\w* ward|icu|opd|emergency|casualty|\bed\b|ot\b|operation theatre|pharmacy|labour room|bed (?:[a-z]+-)*\d+|वार्ड|आईसीयू|इमरजेंसी)"  # noqa: E501
INCIDENT_PROMPT = """You structure hospital safety incident reports dictated by staff (Hindi, English or Hinglish).
Use only what was said. Never add names of people; refer to roles (nurse, patient, attendant, doctor).
Reply with JSON only: {"category": one of [fall, medication_error, needle_stick, violence, equipment,
infection_control, patient_identification, documentation, other], "severity": one of [near_miss, no_harm, minor,
moderate, severe], "location": "as said, or 'not stated'", "when": "as said, or 'not stated'",
"people_involved": ["roles"], "summary": "2 sentences in English", "immediate_action": "as said, or 'not stated'",
"follow_up_needed": "suggested follow-up for the quality team"}"""


def structure_incident_rules(text: str) -> dict[str, Any]:
    low = text.lower()
    category = next((c for c, p in INCIDENT_CATEGORIES if re.search(p, low)), "other")
    severity = next((s for s, p in SEVERITY_RULES if re.search(p, low)), "minor")
    loc = re.search(LOCATIONS, low)
    roles = sorted({r for r in ("nurse", "doctor", "patient", "attendant", "ward boy", "relative", "guard")
                    if r in low} | ({"patient"} if "मरीज़" in text or "मरीज" in text else set()))
    return {"category": category, "severity": severity, "location": loc.group(0) if loc else "not stated",
            "when": "not stated", "people_involved": roles, "summary": text.strip()[:400],
            "immediate_action": "not stated", "follow_up_needed": "Quality team to review and classify."}


async def structure_incident(text: str, llm: Any | None = None) -> tuple[dict[str, Any], str]:
    async with trace("incident_agent", input=text) as t:
        out, source = await _structure_incident(text, llm)
        t.finish(output=out, source="llm" if source.startswith("llm") else "rules")
        return out, source


async def _structure_incident(text: str, llm: Any | None) -> tuple[dict[str, Any], str]:
    rules = structure_incident_rules(text)
    llm = llm or call_llm()
    if not llm.enabled:
        return rules, "rules"
    try:
        parsed, _ = await complete_json(llm, [{"role": "system", "content": INCIDENT_PROMPT},
                                              {"role": "user", "content": text}], IncidentSchema, temperature=0)
    except (LLMUnavailable, ValueError):
        return rules, "rules"
    data = parsed.model_dump()
    if check_numbers(" ".join(str(data.get(k, "")) for k in ("summary", "when", "location")), allowed_numbers(text),
                     "incident_agent"):
        return rules, "rules"
    out = {k: data.get(k) for k in rules}
    out["people_involved"] = [str(p) for p in data.get("people_involved") or []][:8]
    return out, "llm" if llm.last_source == "live" else "llm_recording"


class ExecutiveSummary(BaseModel):
    en: list[str] = Field(min_length=5, max_length=7)
    hi: list[str] = Field(min_length=5, max_length=7)


class IncidentSchema(BaseModel):
    category: Literal[tuple(c for c, _ in INCIDENT_CATEGORIES) + ("other",)]  # type: ignore[valid-type]
    severity: Literal["near_miss", "no_harm", "minor", "moderate", "severe"]
    location: str = "not stated"
    when: str = "not stated"
    people_involved: list[str] = Field(default_factory=list)
    summary: str = Field(min_length=1, max_length=1000)
    immediate_action: str = "not stated"
    follow_up_needed: str = "Quality team to review and classify."
