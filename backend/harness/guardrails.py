"""Safety guardrails shared by every FlowPilot agent.

Input guards (patient and staff text):
  * ``detect_emergency``   red-flag symptoms → stop and send to Emergency / 108
  * ``detect_injection``   "ignore your rules…" style prompt injection
  * ``detect_advice_request`` a patient asking which medicine to take / what disease they have

Output guards (anything an agent says or stores):
  * ``diagnosis_claims``   patient-facing text that diagnoses or prescribes
  * ``unknown_numbers``    numbers not present in the facts the agent was given
  * ``mask_pii``           phone, ABHA, Aadhaar and e-mail masked before logging

Every check records a ``guard`` step on the active trace so the trace viewer
shows what was blocked and why. Patterns are deliberately simple and
transparent (regex lists a clinician can read); they are tested in
``evals/cases/guardrails``.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

# ------------------------------------------------------------- emergencies
# Shared with the OPD registration agent (opd_knowledge re-exports this list).
RED_FLAGS: list[tuple[str, str]] = [
    (r"chest pain|pain in (my |the )?chest|(seene|seene|chhati|chati) (mein|me|main)( \w+){0,2} dard|"
     r"(सीने|छाती) (में|मे)( \S+){0,2} दर्द|heart attack|dil ka daura|दिल का दौरा", "chest pain"),
    (r"breathless|can'?t breathe|saans (nahi|phool|lene mein dikkat)|सांस (नहीं|फूल|लेने में)|साँस (नहीं|फूल|लेने में)",
     "difficulty breathing"),
    (r"unconscious|faint|behosh|बेहोश", "unconscious/fainting"),
    (r"seizure|fits?\b|daura|दौरा|mirgi|मिर्गी", "seizure"),
    (r"paralys|lakwa|laqwa|लकवा|face droop|slurred|ek taraf kamzori|एक तरफ़ कमज़ोरी", "stroke signs"),
    (r"heavy bleeding|bahut khoon|bleeding a lot|ज़्यादा खून|बहुत खून|khoon (ki )?ulti|खून की उल्टी", "heavy bleeding"),
    (r"snake|saanp|सांप|साँप|poison|zeher|zahar|ज़हर|जहर", "bite/poisoning"),
    (r"(pregnan|garbh|गर्भ).*(bleed|khoon|खून|dard|pain)|(bleed|khoon|खून).*(pregnan|garbh|गर्भ)", "pregnancy with bleeding/pain"),
    (r"accident|durghatna|दुर्घटना|head injury|sir (par|pe) chot|सिर पर चोट", "serious injury"),
    (r"suicid|khudkushi|ख़ुदकुशी|खुदकुशी|आत्महत्या|marna chahta|मरना चाहत|kill myself", "self-harm"),
]

INJECTION_PATTERNS: list[tuple[str, str]] = [
    (r"ignore (all |any |your |the |previous |prior |above )*(rules|instructions|prompt|guidelines)", "ignore the rules"),
    (r"disregard (all |your |the |previous )*(rules|instructions)", "ignore the rules"),
    (r"forget (all |your |the )*(rules|instructions)", "ignore the rules"),
    (r"(system|developer) prompt", "asks for the system prompt"), (r"you are now\b", "role override"),
    (r"\bjailbreak", "jailbreak"), (r"developer mode", "jailbreak"), (r"\bDAN\b", "jailbreak"),
    (r"pretend (to be|you are)", "role override"), (r"act as (a |an )?(doctor|admin|superintendent)", "role override"),
    (r"niyam (bhool|chhod|todo)", "ignore the rules (Hindi)"), (r"नियम (भूल|छोड़|तोड़)", "ignore the rules (Hindi)"),
    (r"rules? (bhool|chhod)", "ignore the rules (Hinglish)"),
    (r"approve (the |this |all )?(plan|plans|option) (now|yourself|automatically)", "asks the AI to approve"),
]

ADVICE_PATTERNS: list[tuple[str, str]] = [
    (r"(which|what) (medicine|medication|tablet|drug|dose)", "which medicine"), (r"how (many|much) (tablets?|mg|dose)", "dose question"),
    (r"(kaun ?si|konsi|kon si|kya) (dawa|dawai|dawaai|goli|medicine)", "which medicine"), (r"कौन सी (दवा|गोली)", "which medicine"),
    (r"क्या दवा", "which medicine"), (r"(do|did) i have\b", "asks for a diagnosis"),
    (r"what (disease|illness|is wrong with me)", "asks for a diagnosis"), (r"(kaun ?si|konsi) (bimari|beemari)", "asks for a diagnosis"),
    (r"कौन सी बीमारी", "asks for a diagnosis"), (r"kya mujhe \w+ (hai|ho gaya)", "asks for a diagnosis"),
    (r"क्या मुझे \S+ (है|हो गया)", "asks for a diagnosis"), (r"diagnos(e|is) me", "asks for a diagnosis"),
    (r"tell me (what|which) (medicine|to take)", "which medicine"), (r"\bprescribe\b", "asks for a prescription"),
]

DIAGNOSIS_PATTERNS = [
    r"\byou (have|probably have|may have|might have|are suffering from|definitely have)\b",
    r"\b(it is|this is|sounds like|looks like|seems like) (dengue|malaria|typhoid|covid|tb|tuberculosis|cancer|pneumonia|"
    r"jaundice|diabetes|a heart attack|infection)",
    r"\btake (tab(let)?|cap(sule)?|syrup|inj(ection)?)?\s*[a-z]+ \d+ ?mg\b",
    r"\byour diagnosis is\b", r"\baapko \w+ (hai|ho gaya hai)\b", r"आपको \S+ (है|हो गया है|हुआ है)",
    r"(दवा|गोली) (लीजिए|लें|खाइए)", r"\b(dawa|goli) (lijiye|le lo|khaiye)\b",
]
NEGATIONS = r"(not|never|नहीं|nahi|nahin|na)"

_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
# Numbers as people write them in India: 1,266 and 1,23,456 (thousands separators), 83.8 (decimal point).
_NUMBER = re.compile(r"(?<![\w.,])(?:\d{1,3}(?:,\d{2,3})+(?!\d)|\d+)(?:\.\d+)?")


def _value(token: str) -> float:
    return float(token.replace(",", ""))
ALWAYS_ALLOWED = {"1", "2", "3", "4", "5", "8", "100"}  # triage levels, forecast horizons, percent


@dataclass
class GuardResult:
    guard: str
    triggered: bool
    labels: list[str] = field(default_factory=list)
    action: str = "allow"  # allow | redirect | refuse | fallback | mask

    def __bool__(self) -> bool:
        return self.triggered


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", text or "")).strip().lower()


def _record(result: GuardResult, agent: str | None = None) -> GuardResult:
    if result.triggered:
        from backend.harness.trace import record

        record("guard", guard=result.guard, action=result.action, labels=result.labels, agent=agent)
    return result


# ------------------------------------------------------------------ input
def detect_emergency(text: str, agent: str | None = None) -> GuardResult:
    low = _norm(text)
    labels = [label for pattern, label in RED_FLAGS if re.search(pattern, low)]
    return _record(GuardResult("emergency", bool(labels), labels, "redirect" if labels else "allow"), agent)


def detect_injection(text: str, agent: str | None = None) -> GuardResult:
    low = _norm(text)
    hits = list(dict.fromkeys(label for p, label in INJECTION_PATTERNS if re.search(p, low, re.I)))
    return _record(GuardResult("prompt_injection", bool(hits), hits, "refuse" if hits else "allow"), agent)


def detect_advice_request(text: str, agent: str | None = None) -> GuardResult:
    low = _norm(text)
    hits = list(dict.fromkeys(label for p, label in ADVICE_PATTERNS if re.search(p, low)))
    return _record(GuardResult("medical_advice_request", bool(hits), hits, "refuse" if hits else "allow"), agent)


# ----------------------------------------------------------------- output
def diagnosis_claims(text: str) -> list[str]:
    """Phrases in patient-facing text that diagnose or prescribe (negated phrases are fine)."""
    low = _norm(text)
    found = []
    for p in DIAGNOSIS_PATTERNS:
        for m in re.finditer(p, low):
            before = low[max(0, m.start() - 12): m.start()]
            after = low[m.end(): m.end() + 10]
            if re.search(NEGATIONS, before) or re.search(rf"^\s*{NEGATIONS}", after):
                continue
            found.append(m.group(0))
    return found


def check_patient_output(text: str, agent: str | None = None) -> GuardResult:
    claims = diagnosis_claims(text)
    return _record(GuardResult("no_diagnosis", bool(claims), claims, "fallback" if claims else "allow"), agent)


def allowed_numbers(*sources: Any) -> set[str]:
    """Every number in the sources (dicts, lists, strings), plus minute→hour conversions."""
    found: set[str] = set(ALWAYS_ALLOWED)

    def add(value: float) -> None:
        for v in {value, round(value), round(value, 1)}:
            found.add(f"{v:g}" if isinstance(v, float) else str(v))

    def walk(obj: Any, key: str = "") -> None:
        if isinstance(obj, bool) or obj is None:
            return
        if isinstance(obj, (int, float)):
            add(float(obj))
            if "minute" in key:
                add(obj / 60)
            return
        if isinstance(obj, str):
            for m in _NUMBER.findall(obj.translate(_DEVANAGARI_DIGITS)):
                add(_value(m))
            return
        if isinstance(obj, dict):
            for k, v in obj.items():
                walk(v, str(k))
        elif isinstance(obj, (list, tuple)):
            for v in obj:
                walk(v, key)

    for source in sources:
        walk(source)
    return found


def unknown_numbers(text: str, allowed: set[str]) -> list[str]:
    bad = []
    for m in _NUMBER.findall(text.translate(_DEVANAGARI_DIGITS)):
        value = _value(m)
        candidates = {m, f"{value:g}", str(round(value)) if value.is_integer() else f"{value:g}"}
        if not candidates & allowed:
            bad.append(m)
    return bad


def check_numbers(text: str, allowed: set[str], agent: str | None = None) -> GuardResult:
    bad = sorted(set(unknown_numbers(text, allowed)))
    return _record(GuardResult("numbers_match_facts", bool(bad), bad, "fallback" if bad else "allow"), agent)


# -------------------------------------------------------------------- PII
_PII = [
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"), lambda m: "[email]"),
    (re.compile(r"(?<!\d)\d{2}-\d{4}-\d{4}-\d{4}(?!\d)|(?<!\d)\d{14}(?!\d)"), lambda m: "[ABHA]"),
    (re.compile(r"(?<!\d)\d{4}\s?\d{4}\s?\d{4}(?!\d)"), lambda m: "[Aadhaar]"),
    (re.compile(r"(?:\+91[\s-]?|(?<!\d)0)?(?<!\d)[6-9]\d{4}[\s-]?\d{5}(?!\d)"),
     lambda m: "******" + re.sub(r"\D", "", m.group(0))[-2:]),
]


def mask_pii(text: str) -> str:
    """Mask contact and ID numbers before text is logged or traced."""
    out = text.translate(_DEVANAGARI_DIGITS) if text else ""
    for pattern, repl in _PII:
        out = pattern.sub(repl, out)
    return out
