"""Departments, symptom keywords, red flags and input parsers for OPD self-registration.

The department suggestion is a keyword match, not a diagnosis: it only routes
the patient to a queue, it is shown with a disclaimer, and front-desk staff can
override it. Red-flag phrases send the patient to Emergency instead of an OPD
token.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from backend.harness.guardrails import RED_FLAGS as GUARD_RED_FLAGS
from backend.sim.config import OPD_DEPARTMENTS

DEPARTMENTS: dict[str, dict[str, str]] = {
    "MED": {"en": "General Medicine", "hi": "सामान्य चिकित्सा (मेडिसिन)"},
    "PAED": {"en": "Paediatrics", "hi": "शिशु रोग"},
    "OBG": {"en": "Obstetrics & Gynaecology", "hi": "स्त्री एवं प्रसूति रोग"},
    "SURG": {"en": "General Surgery", "hi": "सर्जरी"},
    "ORTHO": {"en": "Orthopaedics", "hi": "हड्डी रोग"},
    "ENT": {"en": "ENT", "hi": "नाक-कान-गला"},
    "EYE": {"en": "Ophthalmology", "hi": "नेत्र रोग"},
    "DERM": {"en": "Dermatology", "hi": "त्वचा रोग"},
    "DENT": {"en": "Dental", "hi": "दंत रोग"},
    "PSY": {"en": "Psychiatry", "hi": "मानसिक रोग"},
    "CHEST": {"en": "TB & Chest", "hi": "टीबी एवं छाती रोग"},
}
DEPT_NAME_TO_CODE = {d.name: d.code for d in OPD_DEPARTMENTS}
DEFAULT_CONSULT_MINUTES = {d.code: d.consult_minutes for d in OPD_DEPARTMENTS}
DEFAULT_DOCTORS = {d.code: d.doctors for d in OPD_DEPARTMENTS}

# (pattern, label) per department; each hit adds one point.
KEYWORDS: dict[str, list[tuple[str, str]]] = {
    "OBG": [(r"pregnan|garbh|गर्भ|प्रेग्नें", "pregnancy"), (r"period|mahwari|masik|माहवारी|मासिक", "periods"),
            (r"white discharge|safed paani|सफ़ेद पानी|सफेद पानी", "discharge"),
            (r"delivery|prasav|प्रसव|bachchedani|बच्चेदानी", "pregnancy care")],
    "ORTHO": [(r"fracture|haddi|हड्डी|tooti|टूट", "bone"), (r"joint|jod|जोड़|knee|ghutn|घुटन|घुटने", "joint pain"),
              (r"back ?pain|kamar|कमर|neck pain|gardan|गर्दन", "back/neck pain"),
              (r"sprain|moch|मोच|chot|चोट|injur", "injury")],
    "EYE": [(r"\beye|aankh|ankh|आँख|आंख|vision|nazar|नज़र|नजर|dikhai|दिखाई", "eyes")],
    "ENT": [(r"\bear|kaan|कान|hearing|sunai|सुनाई", "ear"), (r"\bnose|naak|नाक|sinus", "nose"),
            (r"throat|gala|gale|गला|गले|tonsil", "throat")],
    "DENT": [(r"tooth|teeth|daant|dant|दांत|दाँत|gum|masood|मसूड़", "teeth/gums")],
    "DERM": [(r"skin|chamdi|चमड़ी|त्वचा|rash|daane|दाने", "skin"), (r"itch|khujli|खुजली|daad|दाद|pimple|muhase|मुहांसे", "itching")],
    "PSY": [(r"anxiety|ghabrahat|घबराहट|depress|udaas|उदास|tension|stress|neend nahi|नींद नहीं|sleep", "mood/sleep")],
    "CHEST": [(r"\btb\b|टीबी|tuberc", "TB"), (r"cough.*(week|month)|khansi.*(hafte|mahine)|खांसी.*(हफ़्ते|हफ्ते|महीने)", "long cough"),
              (r"asthma|dama|दमा", "asthma")],
    "SURG": [(r"lump|ganth|गांठ|hernia|piles|bawaseer|बवासीर|wound|ghav|घाव|abscess|stone|pathri|पथरी|appendi", "lump/wound/stone")],
    "MED": [(r"fever|bukhar|बुखार|taap|ताप", "fever"), (r"sugar|diabet|शुगर|मधुमेह|\bbp\b|blood pressure|बीपी", "sugar/BP"),
            (r"weak|kamzor|कमज़ोर|कमजोर|thakan|थकान", "weakness"), (r"vomit|ulti|उल्टी|loose motion|dast|दस्त|diarr", "stomach upset"),
            (r"stomach|pet dard|pet me dard|पेट|acidity|gas", "stomach"), (r"headache|sir dard|sar dard|सिर दर्द|सर दर्द", "headache"),
            (r"cough|khansi|खांसी|खाँसी|cold|zukam|जुकाम|sardi|सर्दी", "cough/cold")],
}
CHILD_OK_ELSEWHERE = {"EYE", "DENT", "ENT", "ORTHO", "DERM"}

RED_FLAGS = GUARD_RED_FLAGS  # single source of truth: backend/harness/guardrails.py

GENDER_WORDS = {
    "male": r"^(1|m|male|man|boy|पुरुष|आदमी|लड़का|ladka|purush|mard)$",
    "female": r"^(2|f|female|woman|girl|महिला|औरत|लड़की|ladki|stri|स्त्री|aurat)$",
    "other": r"^(3|other|अन्य|anya)$",
}
SKIP = r"^(skip|no|nahi|nahin|nhi|na|नहीं|ना|छोड़ें|छोड़ो|chhodo|0|-)$"
YES = r"^(1|yes|y|haan|ha|han|ji|हाँ|हां|जी|ok|okay|theek|ठीक)$"
NO = r"^(2|no|n|nahi|nahin|nhi|नहीं|ना)$"
_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")


def clean(text: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", text or "")).strip()


def ascii_digits(text: str) -> str:
    return (text or "").translate(_DEVANAGARI_DIGITS)


@dataclass
class Suggestion:
    code: str
    reasons: list[str]
    red_flags: list[str]


def suggest_department(symptoms: str, age: int | None, sex: str | None) -> Suggestion:
    low = clean(symptoms).lower()
    red = [label for pattern, label in RED_FLAGS if re.search(pattern, low)]
    scores: dict[str, int] = {}
    reasons: dict[str, list[str]] = {}
    for code, rules in KEYWORDS.items():
        for pattern, label in rules:
            if re.search(pattern, low):
                if code == "OBG" and sex == "male":
                    continue
                scores[code] = scores.get(code, 0) + 1
                reasons.setdefault(code, []).append(label)
    if not scores:
        code = "MED"
        why = ["no specific department matched; General Medicine sees most problems"]
    else:
        # Specific departments win ties over General Medicine.
        code = max(scores, key=lambda c: (scores[c], c != "MED"))
        why = reasons[code]
    if age is not None and age < 14 and code not in CHILD_OK_ELSEWHERE:
        why = [f"patient is a child (age {age})"] + (why if code != "MED" else [])
        code = "PAED"
    return Suggestion(code, why, red)


def parse_name(text: str) -> str | None:
    t = clean(text)
    t = re.sub(r"^(my name is|name is|naam|mera naam|मेरा नाम|नाम)\s*[:\-]?\s*", "", t, flags=re.I)
    t = re.sub(r"\s*(hai|है)\.?$", "", t).strip(" .")
    if re.search(r"\d", ascii_digits(t)):  # the Devanagari block includes digits (०-९)
        return None
    if not 2 <= len(t) <= 60 or not re.fullmatch(r"[A-Za-zऀ-ॿ .'-]+", t) or not re.search(r"[A-Za-zऀ-ॿ]{2}", t):
        return None
    return t.title() if t.isascii() else t


def parse_age(text: str) -> int | None:
    t = ascii_digits(clean(text)).lower()
    m = re.search(r"(\d{1,3})\s*(month|months|mahine|महीने|महीना)", t)
    if m:
        return 0
    m = re.search(r"\d{1,3}", t)
    if not m:
        return None
    age = int(m.group(0))
    return age if 0 <= age <= 120 else None


def parse_gender(text: str) -> str | None:
    t = clean(text).lower()
    for gender, pattern in GENDER_WORDS.items():
        if re.match(pattern, t):
            return gender
    return None


def parse_phone(text: str) -> str | None:
    digits = re.sub(r"\D", "", ascii_digits(text))
    if digits.startswith("91") and len(digits) == 12:
        digits = digits[2:]
    if digits.startswith("0") and len(digits) == 11:
        digits = digits[1:]
    return digits if re.fullmatch(r"[6-9]\d{9}", digits) else None


def parse_abha(text: str) -> str | None:
    digits = re.sub(r"\D", "", ascii_digits(text))
    if len(digits) != 14:
        return None
    return f"{digits[:2]}-{digits[2:6]}-{digits[6:10]}-{digits[10:]}"


def is_skip(text: str) -> bool:
    return bool(re.match(SKIP, clean(text).lower()))


def is_yes(text: str) -> bool:
    return bool(re.match(YES, clean(text).lower()))


def is_no(text: str) -> bool:
    return bool(re.match(NO, clean(text).lower()))


def mask_phone(phone: str | None) -> str | None:
    return f"******{phone[-4:]}" if phone and len(phone) >= 4 else None


def mask_name(name: str) -> str:
    return " ".join(p[0] + "*" * (len(p) - 1) for p in name.split() if p)
