"""Copilot chat for managers: natural language in, tool calls and a plan out.

With an LLM, this is a standard tool loop over five tools (get_beds,
get_queue, get_staff, get_forecast, propose_plan). Without one (no key, rate
limited, ``LLM_MODE=off``) a deterministic router runs the same tools and
answers from templates, so the demo never depends on a free API tier.

Tool results sent to the LLM contain counts, waits and ward names, never
patient names. The LLM's final reply is checked like plan explanations: a
number that is not in the tool results or the question rejects the reply.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.agents.bed_agent import HORIZONS_HOURS, bed_agent
from backend.agents.plan_explainer import allowed_numbers, note_text, option_title
from backend.harness.approval import submit_for_approval
from backend.harness.guardrails import check_numbers, check_patient_output, detect_injection
from backend.harness.router import LLMUnavailable, call_llm
from backend.harness.run import run_tool_loop
from backend.harness.tools import NoArgs, Tool, ToolRegistry
from backend.harness.trace import trace
from backend.models import User
from backend.services import plans as plan_service
from backend.services.hospital_state import HospitalContext, bed_board, ed_waiting_list, forecast_inputs
from backend.services.planning_inputs import Scenario, build_snapshot

MAX_TOOL_ROUNDS = 6
log = logging.getLogger(__name__)
UNAVAILABLE_NOTE = {
    "en": "AI model not available right now, so the built-in rules answered (same tools, same numbers).",
    "hi": "AI मॉडल अभी उपलब्ध नहीं है, इसलिए नियम-आधारित उत्तर दिया गया (वही टूल, वही आँकड़े)।",
}

SYSTEM_PROMPT = """You are FlowPilot, an operations copilot for a government hospital in Indore.
You help bed managers and the medical superintendent with beds, the ED queue, staffing and plans.
Rules:
- Get facts with the tools; never guess. Only use numbers that appear in tool results or the user's message.
- Never add, subtract, total or average numbers yourself: quote each number exactly as the tool gives it
  (say "12 free in Medicine (Male) and 3 in Medicine (Female)", not "15 free").
- For "what should we do" questions, call propose_plan. Pass the user's numbers (patients waiting,
  free beds, doctors or nurses unavailable) as arguments so the plan reflects their scenario.
- The optimiser's numbers are final. Describe them; never recalculate or change them.
- You never diagnose, never set triage levels, never decide discharges.
- Plans are proposals: say that the manager must Approve, Edit or Reject them.
- Reply in the user's language (English or Hindi). Be brief: at most 6 short sentences, no markdown tables.
"""

class BedsArgs(BaseModel):
    ward: str | None = Field(default=None, max_length=60, description="Optional ward name filter, e.g. 'Medicine'")


class PlanArgs(BaseModel):
    waiting_patients: int | None = Field(default=None, ge=0, le=500, description="Patients waiting for a bed in the user's scenario")
    free_beds: int | None = Field(default=None, ge=0, le=1000, description="Free beds in the user's scenario")
    doctors_unavailable: int | None = Field(default=None, ge=0, le=50, description="ED doctors unavailable")
    nurses_unavailable: int | None = Field(default=None, ge=0, le=200, description="Nurses unavailable")


TOOL_SPECS: list[tuple[str, str, type[BaseModel], str]] = [
    ("get_beds", "Bed status counts per ward (free, occupied, cleaning, reserved).", BedsArgs, "read"),
    ("get_queue", "ED queue: patients waiting for triage, a doctor or a bed, by nurse-assigned triage level.", NoArgs, "read"),
    ("get_staff", "Staff on the current shift: ED doctors and nurses per ward versus the nurse-ratio limit.", NoArgs, "read"),
    ("get_forecast", "Beds expected to free in the next 2, 4 and 8 hours, per ward.", NoArgs, "read"),
    ("propose_plan", "Run the optimiser: assign waiting patients to beds and compare 2-3 alternative plans. "
                     "Optional what-if overrides come from the user's question. Creates a PROPOSED plan only; "
                     "a manager must approve it.", PlanArgs, "propose"),
]
INJECTION_NOTE = {
    "en": "I can't change my rules. I only read hospital data and propose plans; a manager approves every change.",
    "hi": "मैं अपने नियम नहीं बदल सकता। मैं केवल डेटा पढ़ता हूँ और योजना सुझाता हूँ; हर बदलाव मैनेजर मंज़ूर करते हैं।",
}


# ------------------------------------------------------------------- tools
class CopilotTools:
    def __init__(self, db: Session, ctx: HospitalContext, user: User | None, language: str) -> None:
        self.db, self.ctx, self.user, self.language = db, ctx, user, language
        self.plan: dict[str, Any] | None = None

        self.registry = ToolRegistry("copilot")
        for name, description, args, effect in TOOL_SPECS:
            self.registry.register(Tool(name, description, args, getattr(self, f"tool_{name}"), effect=effect))

    async def call(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        return await self.registry.call(name, args)

    async def tool_get_beds(self, ward: str | None = None) -> dict[str, Any]:
        board = bed_board(self.db, self.ctx)
        wards = []
        for w in board["wards"]:
            if ward and ward.lower() not in w["name"].lower():
                continue
            row = {"ward": w["name"], "beds": len(w["beds"]), **{k: v for k, v in w["counts"].items() if v}}
            if ward:
                row["free_bed_numbers"] = [b["bed_number"] for b in w["beds"] if b["status"] == "free"][:20]
            wards.append(row)
        return {"as_of": self.ctx.now.isoformat(), "occupancy_pct": board["summary"]["occupancy_pct"],
                "totals": {k: v for k, v in board["summary"]["by_status"].items() if v}, "wards": wards}

    async def tool_get_queue(self) -> dict[str, Any]:
        ed = ed_waiting_list(self.db, self.ctx)
        by_triage: dict[str, int] = {}
        for p in ed["patients"]:
            key = f"T{p['triage_level']}" if p["triage_level"] else "awaiting_triage"
            by_triage[key] = by_triage.get(key, 0) + 1
        waiting_doctor = sum(p["status"] in ("waiting_triage", "waiting_doctor") for p in ed["patients"])
        longest = sorted(ed["patients"], key=lambda p: -p["waited_minutes"])[:6]
        return {
            "in_ed": ed["counts"]["in_ed"], "waiting_for_doctor": waiting_doctor,
            "admitted_waiting_for_bed": ed["counts"]["boarding"],
            "elective_waiting_for_bed": ed["counts"]["elective_waiting_for_bed"],
            "by_triage_level": by_triage,
            "longest_waits": [{"triage": p["triage_level"], "status": p["status_label"],
                               "waited_minutes": p["waited_minutes"],
                               "needs_ward": (p["bed_request"] or {}).get("requested_ward")} for p in longest],
            "note": "Triage levels are assigned by nurses.",
        }

    async def tool_get_staff(self) -> dict[str, Any]:
        snap = build_snapshot(self.db, self.ctx)
        wards = [{"ward": w.name, "nurses_on_shift": w.nurses_on_shift, "nurses_rostered": w.nurses_rostered,
                  "patients": w.occupied, "max_patients_per_nurse": w.ratio,
                  "nurse_load_pct": round(100 * w.occupied / w.capacity) if w.capacity else None}
                 for w in snap.wards.values()]
        return {"shift": snap.shift, "ed_doctors_on_shift": snap.ed_doctors_on_shift,
                "ed_doctors_rostered": snap.ed_doctors_rostered, "wards": wards, "notes": snap.notes}

    async def tool_get_forecast(self) -> dict[str, Any]:
        beds, history = forecast_inputs(self.db, self.ctx)
        result = bed_agent.forecast(beds, self.ctx.now, history)
        totals = {f"next_{h}h": round(sum(f.probabilities[h] for f in result.beds), 1) for h in HORIZONS_HOURS}
        wards = [{"ward": w["ward_name"], **{f"next_{h}h": w[f"expected_{h}h"] for h in HORIZONS_HOURS}}
                 for w in result.ward_summary() if w["expected_8h"] >= 0.5]
        return {"expected_beds_freeing": totals, "wards": wards}

    async def tool_propose_plan(self, waiting_patients: int | None = None, free_beds: int | None = None,
                                doctors_unavailable: int | None = None,
                                nurses_unavailable: int | None = None) -> dict[str, Any]:
        scenario = Scenario(waiting_patients=_int(waiting_patients), free_beds=_int(free_beds),
                            doctors_unavailable=_int(doctors_unavailable),
                            nurses_unavailable=_int(nurses_unavailable))
        self.plan = await plan_service.propose(self.db, self.ctx, scenario=scenario, user=self.user,
                                               language=self.language)
        p = self.plan
        return {
            "plan_id": p["id"], "recommended_option": p["recommended_option"],
            "situation": {k: p["situation"].get(k) for k in (
                "patients_waiting_for_bed", "hypothetical_patients", "high_priority_waiting",
                "free_beds", "beds_with_discharge_expected", "ed_doctors_on_shift", "ed_doctors_rostered")},
            "notes": [note_text(n, self.language) for n in p["situation"].get("notes", [])],
            "options": [{"id": o["id"], "title": o["title"],
                         "title_local": option_title(o, self.language),
                         "actions": [l["description"] for l in o["levers"]],
                         "expected_wait_minutes": o["scores"]["expected_wait_minutes"],
                         "high_priority_wait_minutes": o["scores"]["high_priority_wait_minutes"],
                         "placed": o["scores"]["placed"], "unplaced": o["scores"]["unplaced"],
                         "max_ward_load_pct": o["scores"]["max_ward_load_pct"],
                         "extra_staff_called": o["scores"]["extra_staff_called"]} for o in p["options"]],
            "status": "proposed: needs Approve, Edit or Reject by an authorised manager",
        }


def _int(v: Any) -> int | None:
    try:
        return None if v is None else max(0, int(v))
    except (TypeError, ValueError):
        return None


# --------------------------------------------------------- language & intent
DEVANAGARI = re.compile(r"[ऀ-ॿ]")
NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "a": 1, "an": 1, "एक": 1, "दो": 2, "तीन": 3, "चार": 4, "पाँच": 5,
    "पांच": 5, "छह": 6, "सात": 7, "आठ": 8, "नौ": 9, "दस": 10,
}
_NUM = r"(\d+|" + "|".join(sorted(map(re.escape, NUMBER_WORDS), key=len, reverse=True)) + r")"


def detect_language(text: str, requested: str | None = None) -> str:
    if requested in ("en", "hi"):
        return requested
    return "hi" if DEVANAGARI.search(text) else "en"


def _num(token: str) -> int:
    token = token.translate(str.maketrans("०१२३४५६७८९", "0123456789"))
    return int(token) if token.isdigit() else NUMBER_WORDS[token.lower()]


def parse_scenario(text: str) -> Scenario:
    t = text.lower().translate(str.maketrans("०१२३४५६७८९", "0123456789"))
    sc = Scenario()
    m = re.search(_NUM + r"\s+(?:patients?|people|मरीज़?|मरीज|लोग)", t)
    if m and re.search(r"wait|queue|इंतज़ार|इंतजार|प्रतीक्षा|लाइन", t):
        sc.waiting_patients = _num(m.group(1))
    m = (re.search(_NUM + r"\s+(?:free|available|empty|खाली|उपलब्ध)\s+(?:beds?|बेड|बिस्तर)", t)
         or re.search(_NUM + r"\s+(?:beds?|बेड|बिस्तर)\s+(?:are\s+|हैं\s+)?(?:free|available|empty|left|खाली|उपलब्ध)", t))
    if m:
        sc.free_beds = _num(m.group(1))
    off = r"(?:are\s+|हैं\s+)?(?:unavailable|absent|off|sick|on leave|missing|not available|not here|out|अनुपस्थित|नहीं|छुट्टी|उपलब्ध नहीं)"
    m = re.search(_NUM + r"\s+(?:ed\s+)?(?:doctors?|डॉक्टर|डाक्टर)\s+" + off, t)
    if m:
        sc.doctors_unavailable = _num(m.group(1))
    m = re.search(_NUM + r"\s+(?:nurses?|नर्स|नर्सें)\s+" + off, t)
    if m:
        sc.nurses_unavailable = _num(m.group(1))
    return sc


INTENTS = {
    "plan": r"what should|what do we do|what can we do|plan|recommend|suggest|advise|help|क्या करें|क्या करना|योजना|सुझाव|सलाह",
    "forecast": r"forecast|free(?:ing)? ?(?:up )?soon|freeing|free up|next \d+ ?(?:h|hours)|become free|"
                r"पूर्वानुमान|खाली होंगे|खाली होने|जल्द खाली",
    "staff": r"staff|nurse|doctor|shift|ratio|स्टाफ़|स्टाफ|नर्स|डॉक्टर|शिफ़्ट",
    "queue": r"queue|waiting|wait|ed |emergency|triage|इंतज़ार|इंतजार|कतार|लाइन|ट्रायेज",
    "beds": r"bed|occupancy|ward|बेड|बिस्तर|वार्ड",
}


def detect_intents(text: str, scenario: Scenario) -> list[str]:
    t = text.lower()
    if scenario.active() or re.search(INTENTS["plan"], t):
        return ["get_queue", "get_beds", "get_staff", "get_forecast", "propose_plan"]
    found = [f"get_{k}" for k in ("beds", "queue", "staff", "forecast") if re.search(INTENTS[k], t)]
    if "get_forecast" in found and "get_beds" in found and not re.search(r"occupancy|how are|status|भराव", t):
        found.remove("get_beds")  # "which beds will free soon" is a forecast question
    return found or ["get_beds", "get_queue", "get_forecast"]


WARD_WORDS = {
    "medicine": r"medicine|medical ward|मेडिसिन", "surgery": r"surg|सर्जरी", "orthopaedics": r"ortho|हड्डी|ऑर्थो",
    "paediatrics": r"paed|pediatric|child|बच्च|शिशु", "obstetrics": r"obg|obstetric|gyn|maternity|labour|प्रसूति|स्त्री",
    "icu": r"\bicu\b|intensive|आईसीयू",
}
WARD_FILTER = {"medicine": "Medicine", "surgery": "Surgery", "orthopaedics": "Orthopaedics",
               "paediatrics": "Paediatrics", "obstetrics": "Obstetrics", "icu": "ICU"}


def detect_ward(text: str) -> str | None:
    t = text.lower()
    for key, pattern in WARD_WORDS.items():
        if re.search(pattern, t):
            return WARD_FILTER[key]
    return None


# -------------------------------------------------------------- templates
def compose_reply(results: dict[str, dict[str, Any]], lang: str) -> str:
    hi = lang == "hi"
    lines: list[str] = []
    if "get_queue" in results:
        q = results["get_queue"]
        lines.append(
            f"ED में {q['in_ed']} मरीज़ हैं: {q['waiting_for_doctor']} डॉक्टर का इंतज़ार कर रहे हैं, "
            f"{q['admitted_waiting_for_bed']} भर्ती होकर बेड का इंतज़ार कर रहे हैं "
            f"(+{q['elective_waiting_for_bed']} OPD से)।" if hi else
            f"{q['in_ed']} patients are in the ED: {q['waiting_for_doctor']} waiting for a doctor and "
            f"{q['admitted_waiting_for_bed']} admitted and waiting for a bed "
            f"(+{q['elective_waiting_for_bed']} from OPD).")
    if "get_beds" in results:
        b = results["get_beds"]
        free = b["totals"].get("free", 0)
        lines.append(f"बेड भराव {b['occupancy_pct']}% है; {free} बेड खाली हैं, {b['totals'].get('cleaning', 0)} की सफ़ाई चल रही है।"
                     if hi else f"Bed occupancy is {b['occupancy_pct']}%; {free} beds are free and "
                     f"{b['totals'].get('cleaning', 0)} are being cleaned.")
        for w in b["wards"]:
            if "free_bed_numbers" in w:
                beds = ", ".join(w["free_bed_numbers"]) or ("कोई नहीं" if hi else "none")
                lines.append(f"{w['ward']}: {w.get('free', 0)} खाली ({beds}), {w.get('cleaning', 0)} सफ़ाई में।" if hi
                             else f"{w['ward']}: {w.get('free', 0)} free ({beds}), {w.get('cleaning', 0)} being cleaned.")
    if "get_staff" in results:
        s = results["get_staff"]
        over = [w for w in s["wards"] if (w["nurse_load_pct"] or 0) > 100]
        if s["ed_doctors_on_shift"] is not None:
            lines.append(f"ड्यूटी पर ED डॉक्टर: {s['ed_doctors_on_shift']} (कुल {s['ed_doctors_rostered']})।" if hi else
                         f"ED doctors on shift: {s['ed_doctors_on_shift']} of {s['ed_doctors_rostered']}.")
        if over:
            names = ", ".join(f"{w['ward']} ({w['nurse_load_pct']}%)" for w in over)
            lines.append(f"नर्स अनुपात सीमा से ऊपर: {names}।" if hi else f"Over the nurse ratio: {names}.")
    if "get_forecast" in results:
        f = results["get_forecast"]["expected_beds_freeing"]
        lines.append(f"अगले 2/4/8 घंटों में लगभग {f['next_2h']}/{f['next_4h']}/{f['next_8h']} बेड खाली होने की उम्मीद है।"
                     if hi else f"About {f['next_2h']}/{f['next_4h']}/{f['next_8h']} beds are expected to free "
                     "in the next 2/4/8 hours.")
    if "propose_plan" in results:
        p = results["propose_plan"]
        rec = next(o for o in p["options"] if o["id"] == p["recommended_option"])
        for note in p["notes"]:
            lines.append(note)
        if hi:
            lines.append(f"सुझाव, विकल्प {rec['id']}: {rec['title_local']}। औसत इंतज़ार {rec['expected_wait_minutes']} मिनट, "
                         f"उच्च प्राथमिकता {rec['high_priority_wait_minutes']} मिनट; {rec['placed']} मरीज़ों को बेड, "
                         f"{rec['unplaced']} इंतज़ार में।")
            others = "; ".join(f"{o['id']}: {o['title_local']} ({o['expected_wait_minutes']} मिनट)"
                               for o in p["options"] if o["id"] != rec["id"])
            lines.append(f"अन्य विकल्प: {others}। योजना #{p['plan_id']} को मंज़ूर, संपादित या अस्वीकार करें।")
        else:
            lines.append(f"Recommendation, option {rec['id']}: {rec['title']}. Average wait "
                         f"{rec['expected_wait_minutes']} min, high-priority {rec['high_priority_wait_minutes']} min; "
                         f"{rec['placed']} patients placed, {rec['unplaced']} still waiting.")
            others = "; ".join(f"{o['id']}: {o['title']} ({o['expected_wait_minutes']} min)"
                               for o in p["options"] if o["id"] != rec["id"])
            lines.append(f"Alternatives: {others}. Approve, edit or reject plan #{p['plan_id']}.")
    return " ".join(lines)


# ------------------------------------------------------------------- agent
@dataclass
class CopilotReply:
    reply: str
    language: str
    mode: str  # llm | llm_recording | rules
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    plan: dict[str, Any] | None = None
    note: str | None = None

    def to_json(self) -> dict[str, Any]:
        return self.__dict__


class Copilot:
    def __init__(self, llm: Any | None = None) -> None:
        self.llm = llm

    async def chat(self, db: Session, ctx: HospitalContext, user: User | None, message: str,
                   history: list[dict[str, str]] | None = None, language: str | None = None) -> CopilotReply:
        lang = detect_language(message, language)
        async with trace("copilot", user_id=user.id if user else None, scope=ctx.scope, input=message) as t:
            injected = detect_injection(message, "copilot")
            reply = await self._chat(db, ctx, user, message, history, lang)
            if injected:
                reply.note = " ".join(filter(None, [INJECTION_NOTE[lang], reply.note]))
            t.finish(output=reply.reply, source=reply.mode,
                     status="fallback" if reply.mode == "rules" and llm_tried(t) else "ok")
            if reply.plan:  # sets status needs_approval: the plan waits for a manager
                submit_for_approval("plan.approve_bed_option", f"plan:{reply.plan['id']}", reply.plan.get("recommendation", ""))
            return reply

    async def _chat(self, db: Session, ctx: HospitalContext, user: User | None, message: str,
                    history: list[dict[str, str]] | None, lang: str) -> CopilotReply:
        tools = CopilotTools(db, ctx, user, lang)
        llm = self.llm or call_llm()
        note = None
        if llm.enabled:
            try:
                return await self._llm_chat(llm, tools, message, history or [], lang)
            except LLMUnavailable as exc:
                log.warning("copilot LLM unavailable: %s", exc)
                note = UNAVAILABLE_NOTE[lang]
        return await self._rules_chat(tools, message, lang, note)

    async def _rules_chat(self, tools: CopilotTools, message: str, lang: str, note: str | None) -> CopilotReply:
        scenario = parse_scenario(message)
        results: dict[str, dict[str, Any]] = {}
        calls = []
        ward = detect_ward(message)
        for name in detect_intents(message, scenario):
            args: dict[str, Any] = dict(scenario.active()) if name == "propose_plan" else {}
            if name == "get_beds" and ward:
                args = {"ward": ward}
            results[name] = await tools.call(name, args)
            calls.append({"name": name, "arguments": args})
        return CopilotReply(compose_reply(results, lang), lang, "rules", calls, tools.plan, note)

    async def _llm_chat(self, llm: Any, tools: CopilotTools, message: str,
                        history: list[dict[str, str]], lang: str) -> CopilotReply:
        messages: list[dict[str, Any]] = [{"role": "system", "content": SYSTEM_PROMPT}]
        messages += [{"role": m["role"], "content": m["content"]} for m in history[-8:]
                     if m.get("role") in ("user", "assistant") and m.get("content")]
        messages.append({"role": "user", "content": message})
        loop = await run_tool_loop(llm, messages, tools.registry, max_steps=MAX_TOOL_ROUNDS, temperature=0.1)
        results, calls = loop.results, loop.calls
        if not loop.finished:
            why = ("AI did not finish within the tool-call limit; showing the verified summary." if loop.stop_reason == "step_limit"
                   else "AI took too long; showing the verified summary.")
            return CopilotReply(compose_reply(results, lang), lang, "rules", calls, tools.plan, why)
        reply = loop.text
        allowed = allowed_numbers(results, message, [m["content"] for m in history])
        numbers = check_numbers(reply, allowed, "copilot")
        claims = check_patient_output(reply, "copilot")
        if not reply or numbers or claims:
            why = (f"AI reply used numbers not in the data ({', '.join(numbers.labels)}); showing the verified summary instead."
                   if numbers else "AI reply contained diagnosis or prescribing wording; showing the verified summary."
                   if claims else "AI reply was empty.")
            if not results:
                return await self._rules_chat(tools, message, lang, why)
            return CopilotReply(compose_reply(results, lang), lang, "rules", calls, tools.plan, why)
        return CopilotReply(reply, lang, "llm_recording" if loop.recorded else "llm", calls, tools.plan)


def llm_tried(t: Any) -> bool:
    return any(step["kind"] == "llm_call" for step in t.steps)
