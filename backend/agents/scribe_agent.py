"""AI scribe: transcript -> structured note -> document drafts.

Safety design
-------------
* The LLM must return, for every item, a verbatim ``evidence`` quote from the
  transcript. Items whose quote is not actually in the transcript are removed
  (and listed in ``warnings``): an assessment the doctor did not say cannot
  survive this check, whatever the model writes.
* Medicine doses and durations must use numbers that appear in the quoted
  sentence; otherwise the medicine is flagged ``needs_check``.
* Without an LLM, ``scribe_rules`` extracts the note from the doctor's own
  sentences (grounded by construction).
* Document drafts are filled from the structured note by templates; anything
  the note does not contain becomes a ``[placeholder]`` that must be filled or
  removed before signing.
"""

from __future__ import annotations

import json
import re
from datetime import date, timedelta
from typing import Any

from backend.agents import prompts
from backend.agents.prompts import UNCLEAR
from backend.agents.scribe_rules import DRUGS, NUMBER_WORDS, extract_note, normalize
from backend.harness.approval import submit_for_approval
from backend.harness.router import LLMUnavailable, call_llm
from backend.harness.run import complete_json
from backend.harness.trace import record, trace

LIST_SECTIONS = ("chief_complaints", "history", "examination", "assessment", "plan",
                 "investigations", "advice", "follow_up")
SECTION_TITLES = {
    "chief_complaints": "Chief complaints", "history": "History", "examination": "Examination",
    "assessment": "Assessment (as stated by the doctor)", "plan": "Plan",
    "investigations": "Investigations", "advice": "Advice", "follow_up": "Follow-up",
}
DOCUMENT_KINDS = ("prescription", "referral_letter", "medical_certificate", "discharge_summary")
DOCUMENT_TITLES = {"prescription": "Prescription", "referral_letter": "Referral letter",
                   "medical_certificate": "Medical certificate", "discharge_summary": "Discharge summary"}
PLACEHOLDER = re.compile(r"\[[^\]\n]{1,80}\]")  # includes "[unclear – please verify]"

SYSTEM_PROMPT = prompts.SCRIBE + """

Output format (required so the hospital system can verify the draft):
- Each list item is {"text": "...", "evidence": "..."} where "evidence" is an exact quote copied from the
  transcript (original language and script) that supports the item. Items without a real quote are discarded.
- Medicines the patient says they already take are history, not new prescriptions. "Do not take X" is advice.
- Optional extra fields if the doctor said them: advice, referral {to, reason, evidence}, rest_days {days, evidence}.
- Reply with JSON only:
{"chief_complaints":[{"text":"","evidence":""}],"history":[...],"examination":[...],"assessment":[...],
 "plan":[...],"investigations":[...],"advice":[...],"follow_up":[...],
 "medicines":[{"name":"","form":"Tab|Cap|Syrup|Inj|Sachet|null","dose":"","frequency":"","duration":"",
   "instructions":"","evidence":""}],
 "referral":{"to":"","reason":"","evidence":""} or null,
 "rest_days":{"days":0,"evidence":""} or null}
"""


# ------------------------------------------------------------- grounding
class Grounding:
    def __init__(self, transcript: str) -> None:
        self.norm = normalize(transcript)
        self.tokens = set(self.norm.split())

    def check(self, evidence: Any) -> bool:
        if not isinstance(evidence, str):
            return False
        ev = normalize(evidence).strip(" .")
        if len(ev) < 3:
            return False
        if ev in self.norm:
            return True
        words = [w.strip(".") for w in ev.split() if len(w.strip(".")) > 1]
        if len(words) < 3:
            return False
        return sum(w in self.tokens for w in words) / len(words) >= 0.85


def numbers_in(text: str) -> set[float]:
    found = {float(n) for n in re.findall(r"\d+(?:\.\d+)?", text or "")}
    for word in re.findall(r"[\wऀ-ॿ]+", (text or "").lower()):
        if word in NUMBER_WORDS:
            found.add(float(NUMBER_WORDS[word]))
    return found


def _drug_named(name: str, evidence: str) -> bool:
    low_ev, low_name = evidence.lower(), (name or "").lower()
    if low_name and low_name in low_ev:
        return True
    for canonical, spellings in DRUGS.items():
        if canonical.lower() == low_name or low_name in spellings:
            return any(s in low_ev for s in spellings)
    return False


def validate_note(raw: dict[str, Any], transcript: str) -> tuple[dict[str, Any], list[str]]:
    """Keep only items grounded in the transcript; flag unverifiable doses."""
    g = Grounding(transcript)
    warnings: list[str] = []
    note: dict[str, Any] = {}
    for section in LIST_SECTIONS:
        kept = []
        for item in raw.get(section) or []:
            if not isinstance(item, dict) or not str(item.get("text", "")).strip():
                continue
            if g.check(item.get("evidence")):
                kept.append({"text": str(item["text"]).strip(), "evidence": item["evidence"]})
                if UNCLEAR in str(item["text"]):
                    warnings.append(f"Unclear in {section.replace('_', ' ')}: “{item['text']}”: please verify")
            else:
                warnings.append(f"Removed from {SECTION_TITLES[section].split(' (')[0].lower()}: "
                                f"“{item['text']}” (not found in the transcript)")
        note[section] = kept

    meds = []
    for m in raw.get("medicines") or []:
        if not isinstance(m, dict) or not m.get("name"):
            continue
        if not g.check(m.get("evidence")):
            warnings.append(f"Removed medicine “{m['name']}”: not found in the transcript")
            continue
        med = {k: (str(m.get(k)).strip() if m.get(k) not in (None, "", "null") else None)
               for k in ("name", "form", "dose", "frequency", "duration", "instructions")}
        med["evidence"] = m["evidence"]
        problems = []
        if not _drug_named(med["name"], m["evidence"]):
            problems.append("name not matched in the quote")
        quoted = numbers_in(m["evidence"])
        for field in ("dose", "duration"):
            if med[field] and not numbers_in(med[field]) <= quoted:
                problems.append(f"{field} number not in the quote")
        if not med["dose"] and med["name"] != "ORS":
            problems.append("dose missing")
        if any(UNCLEAR in (med[f] or "") for f in ("name", "dose", "frequency", "duration")):
            problems.append("marked unclear")
        med["needs_check"] = bool(problems) or not med["frequency"]
        if problems:
            warnings.append(f"Check {med['name']}: " + "; ".join(problems))
        meds.append(med)
    note["medicines"] = meds

    ref = raw.get("referral")
    note["referral"] = None
    if isinstance(ref, dict) and (ref.get("to") or ref.get("reason")):
        if g.check(ref.get("evidence")):
            note["referral"] = {"to": ref.get("to") or None, "reason": ref.get("reason") or None,
                                "evidence": ref["evidence"]}
        else:
            warnings.append("Removed referral: not found in the transcript")
    rest = raw.get("rest_days")
    note["rest_days"] = None
    if isinstance(rest, dict) and rest.get("days"):
        try:
            days = int(rest["days"])
        except (TypeError, ValueError):
            days = 0
        if days and g.check(rest.get("evidence")) and float(days) in numbers_in(rest["evidence"]):
            note["rest_days"] = {"days": days, "evidence": rest["evidence"]}
        else:
            warnings.append("Removed rest advice: number of days not found in the transcript")
    return note, warnings


def _parse_json(text: str) -> dict[str, Any] | None:
    match = re.search(r"\{.*\}", text or "", re.S)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


# ---------------------------------------------------------------- agent
class ScribeAgent:
    name = "scribe_agent"

    def __init__(self, llm: Any | None = None) -> None:
        self.llm = llm

    async def structure(self, transcript: str) -> tuple[dict[str, Any], str, list[str]]:
        """Return (note, source, warnings). Source: llm | llm_recording | rules."""
        async with trace("scribe_agent", input=transcript) as t:
            note, source, warnings = await self._structure(transcript)
            t.finish(output={k: note.get(k) for k in ("assessment", "medicines")}, source=source,
                     status="fallback" if source == "rules" and any(st["kind"] == "llm_call" for st in t.steps) else "ok")
            t.step("validation", warnings=len(warnings), unclear=sum(UNCLEAR in w for w in warnings))
            if warnings:
                record_guard_warnings(warnings)
            submit_for_approval("scribe.sign", "scribe_draft", f"{len(note.get('medicines') or [])} medicines")
            return note, source, warnings

    async def _structure(self, transcript: str) -> tuple[dict[str, Any], str, list[str]]:
        rules_note = extract_note(transcript)
        llm = self.llm or call_llm()
        fallback_reason = None
        if llm.enabled:
            try:
                raw, _ = await complete_json(llm, [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": "TRANSCRIPT:\n" + transcript},
                ], temperature=0)
                note, warnings = validate_note(raw, transcript)  # evidence grounding, no invented medicines
                llm_meds = {drug_key(m["name"]) for m in note["medicines"]}
                for m in rules_note["medicines"]:
                    if drug_key(m["name"]) not in llm_meds:
                        warnings.append(f"The transcript mentions {m['name']} with a dose, but the "
                                        "AI note does not list it: check the medicines.")
                source = "llm" if llm.last_source == "live" else "llm_recording"
                return note, source, warnings
            except ValueError:
                fallback_reason = "AI reply was not valid JSON"
            except LLMUnavailable:
                fallback_reason = None
        warnings = ["Drafted with built-in rules (AI model not available): sections keep the doctor's "
                    "own words; please review each one."]
        if fallback_reason:
            warnings.insert(0, fallback_reason)
        return rules_note, "rules", warnings

    # ------------------------------------------------------------ documents
    def draft(self, kind: str, note: dict[str, Any], ctx: dict[str, Any]) -> str:
        if kind not in DOCUMENT_KINDS:
            raise ValueError(f"Unknown document {kind}")
        return getattr(self, f"_draft_{kind}")(note, ctx)

    @staticmethod
    def _header(ctx, title):
        p = ctx.get("patient") or {}
        lines = [
            ctx.get("hospital") or "[Hospital name]",
            title.upper(),
            f"Date: {ctx['date']}",
            f"Patient: {p.get('name') or '[Patient name]'}   Age/Sex: "
            f"{p.get('age') if p.get('age') is not None else '[Age]'}/{(p.get('sex') or '[Sex]')[:1].upper()}",
        ]
        if p.get("abha_id"):
            lines.append(f"ABHA: {p['abha_id']}")
        if ctx.get("encounter_label"):
            lines.append(ctx["encounter_label"])
        return lines + [""]

    @staticmethod
    def _items(note, section, empty="—"):
        items = note.get(section) or []
        return [f"- {i['text']}" for i in items] or [empty]

    @staticmethod
    def _sign(ctx):
        return ["", f"Dr {ctx.get('doctor') or '[Doctor name]'}", "Signature: ______________",
                f"Registration no.: {ctx.get('registration_no') or '[Registration no.]'}"]

    def _draft_prescription(self, note, ctx):
        lines = self._header(ctx, "Prescription")
        lines += ["Diagnosis / assessment:"] + self._items(note, "assessment", "[As per doctor]") + [""]
        lines.append("Rx")
        meds = note.get("medicines") or []
        if not meds:
            lines.append("[No medicines]")
        for i, m in enumerate(meds, 1):
            name = " ".join(x for x in (m.get("form"), m.get("name"), m.get("dose")) if x)
            parts = [m.get("frequency") or "[frequency]", _duration(m)]
            parts = [p for p in parts if p]
            if m.get("instructions"):
                parts.append(m["instructions"])
            lines.append(f"{i}. {name}: {', '.join(parts)}")
            lines.append(f"   ({hindi_instructions(m)})")
        if note.get("investigations"):
            lines += ["", "Investigations:"] + self._items(note, "investigations")
        if note.get("advice"):
            lines += ["", "Advice:"] + self._items(note, "advice")
        lines += ["", "Follow-up:"] + self._items(note, "follow_up", "[Follow-up]")
        return "\n".join(lines + self._sign(ctx))

    def _draft_referral_letter(self, note, ctx):
        ref = note.get("referral") or {}
        lines = self._header(ctx, "Referral letter")
        lines += [f"To: {ref.get('to') or '[Department / hospital]'}", "",
                  "Respected Sir/Madam,", "",
                  f"I am referring the above patient for {ref.get('reason') or '[reason for referral]'}.", "",
                  "Presenting complaints:"] + self._items(note, "chief_complaints") + [
                  "", "Relevant history:"] + self._items(note, "history") + [
                  "", "Examination:"] + self._items(note, "examination") + [
                  "", "Assessment (as stated):"] + self._items(note, "assessment") + [
                  "", "Investigations advised/done:"] + self._items(note, "investigations") + [
                  "", "Treatment given:"]
        meds = note.get("medicines") or []
        lines += [f"- {' '.join(x for x in (m.get('form'), m.get('name'), m.get('dose')) if x)} "
                  f"{m.get('frequency') or ''}".rstrip() for m in meds] or ["—"]
        lines += ["", "Kindly evaluate and manage further.", "Thank you."]
        return "\n".join(lines + self._sign(ctx))

    def _draft_medical_certificate(self, note, ctx):
        p = ctx.get("patient") or {}
        rest = note.get("rest_days") or {}
        today = date.fromisoformat(ctx["iso_date"])
        days = rest.get("days")
        period = (f"{days} days, from {today:%d %b %Y} to {today + timedelta(days=days - 1):%d %b %Y}"
                  if days else "[number of days, from / to]")
        assessment = "; ".join(i["text"].strip().rstrip(".।") for i in note.get("assessment") or []) or "[condition]"
        lines = self._header(ctx, "Medical certificate")
        lines += [
            f"This is to certify that {p.get('name') or '[Patient name]'}, aged "
            f"{p.get('age') if p.get('age') is not None else '[Age]'} years, was examined by me on {ctx['date']}.",
            "",
            f"Condition: {assessment}.",
            f"The patient is advised rest for {period}.",
            "",
            "This certificate is issued on the request of the patient for official purposes.",
        ]
        return "\n".join(lines + self._sign(ctx))

    def _draft_discharge_summary(self, note, ctx):
        lines = self._header(ctx, "Discharge summary")
        lines += [f"Date of admission: {ctx.get('admitted_on') or '[Date of admission]'}",
                  f"Date of discharge: {ctx['date']}", "",
                  "Diagnosis (as stated):"] + self._items(note, "assessment", "[Diagnosis]") + [
                  "", "Presenting complaints:"] + self._items(note, "chief_complaints") + [
                  "", "Findings:"] + self._items(note, "examination") + [
                  "", "Course in hospital: [Course in hospital]",
                  "Condition at discharge: [Condition at discharge]", "",
                  "Medicines on discharge:"]
        meds = note.get("medicines") or []
        lines += [f"{i}. {' '.join(x for x in (m.get('form'), m.get('name'), m.get('dose')) if x)}: "
                  + ", ".join(x for x in (m.get("frequency") or "[frequency]", _duration(m)) if x)
                  for i, m in enumerate(meds, 1)] or ["—"]
        lines += ["", "Advice:"] + self._items(note, "advice") + ["", "Follow-up:"] + self._items(
            note, "follow_up", "[Follow-up]")
        return "\n".join(lines + self._sign(ctx))


def _duration(m: dict[str, Any]) -> str | None:
    """As-needed and through-the-day medicines have no fixed course; others need one."""
    if m.get("duration"):
        return m["duration"]
    freq = m.get("frequency") or ""
    return None if ("SOS" in freq or "through the day" in freq) else "[duration]"


FREQ_HI = {
    "Once a day (OD)": "दिन में एक बार", "Twice a day (BD)": "दिन में दो बार",
    "Three times a day (TDS)": "दिन में तीन बार", "Four times a day (QID)": "दिन में चार बार",
    "Once at night (HS)": "रात को एक बार", "When needed (SOS)": "ज़रूरत पड़ने पर",
    "Sips through the day": "दिन भर थोड़ा-थोड़ा",
}
TIMING_HI = {"after food": "खाने के बाद", "before food": "खाने से पहले",
             "before breakfast": "नाश्ते से पहले", "on an empty stomach": "खाली पेट"}


def hindi_instructions(m: dict[str, Any]) -> str:
    parts = [FREQ_HI.get(m.get("frequency") or "", m.get("frequency") or "")]
    d = m.get("duration") or ""
    d = re.sub(r"\bdays?\b", "दिन", d)
    d = re.sub(r"\bweeks?\b", "हफ़्ते", d)
    d = re.sub(r"\bmonths?\b", "महीना", d)
    if d:
        parts.append(d)
    for en, hi in TIMING_HI.items():
        if en in (m.get("instructions") or ""):
            parts.append(hi)
    return ", ".join(p for p in parts if p)


def render_note(note: dict[str, Any]) -> str:
    """Plain-text consultation note stored in ``clinical_notes``."""
    out = []
    for section in LIST_SECTIONS:
        items = note.get(section) or []
        if items:
            out.append(SECTION_TITLES[section].split(" (")[0] + ":")
            out += [f"- {i['text']}" for i in items]
    meds = note.get("medicines") or []
    if meds:
        out.append("Medicines:")
        for m in meds:
            out.append("- " + ", ".join(x for x in (
                " ".join(y for y in (m.get("form"), m.get("name"), m.get("dose")) if y),
                m.get("frequency"), m.get("duration"), m.get("instructions")) if x))
    if note.get("referral"):
        r = note["referral"]
        out.append(f"Referral: {r.get('to') or '—'}" + (f" ({r['reason']})" if r.get("reason") else ""))
    if note.get("rest_days"):
        out.append(f"Rest advised: {note['rest_days']['days']} days")
    return "\n".join(out)


def placeholders(text: str) -> list[str]:
    return PLACEHOLDER.findall(text or "")


def record_guard_warnings(warnings: list[str]) -> None:
    """Grounding failures (unsupported items, unclear medicines) shown on the trace."""
    dropped = [w for w in warnings if "not supported" in w.lower() or "removed" in w.lower() or "unclear" in w.lower()]
    if dropped:
        record("guard", guard="scribe_grounding", action="flag", labels=dropped[:5])


_FORMS = r"(tab(let)?s?|cap(sule)?s?|syr(up)?|inj(ection)?|susp(ension)?|drops?|sachets?|ointment|cream|gel|oint)\.?"


def drug_key(name: str) -> str:
    """'Tablet Cetirizine' and 'Cetirizine' are the same medicine for the cross-check."""
    words = [w for w in re.sub(r"[^a-z0-9 ]", " ", name.lower()).split() if not re.fullmatch(_FORMS, w)]
    return " ".join(words)
