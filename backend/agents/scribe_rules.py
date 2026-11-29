"""Rule-based extraction of a clinical note from an English/Hindi/Hinglish transcript.

Used when no LLM is available, and as a safety net. Every item it produces is a
sentence (or part of one) that is in the transcript, so it cannot invent
anything; it can only miss or misfile. Sections keep the doctor's own words
(no translation); medicines are normalised to English generic names.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

# canonical name -> spellings heard in OPD dictation (Latin and Devanagari)
DRUGS: dict[str, tuple[str, ...]] = {
    "Paracetamol": ("paracetamol", "pcm", "crocin", "dolo", "पैरासिटामोल", "पेरासिटामोल"),
    "Ibuprofen": ("ibuprofen", "brufen", "आइबुप्रोफेन"),
    "Aspirin": ("aspirin", "एस्पिरिन"),
    "ORS": ("ors", "ओआरएस"),
    "Metformin": ("metformin", "मेटफॉर्मिन", "मेटफार्मिन"),
    "Glimepiride": ("glimepiride", "ग्लिमेपिराइड", "ग्लिमिपिराइड"),
    "Cetirizine": ("cetirizine", "सेट्रिज़िन", "सेट्रिजिन", "सिट्रिज़िन"),
    "Ascoril": ("ascoril", "एस्कोरिल"),
    "Amoxicillin": ("amoxicillin", "amoxycillin", "एमोक्सिसिलिन"),
    "Azithromycin": ("azithromycin", "azithral", "एज़िथ्रोमाइसिन"),
    "Pantoprazole": ("pantoprazole", "pan 40", "पैंटोप्राज़ोल"),
    "Omeprazole": ("omeprazole", "ओमेप्राज़ोल"),
    "Ondansetron": ("ondansetron", "ondem", "ओन्डेनसेट्रॉन"),
    "Domperidone": ("domperidone", "डोमपेरिडोन"),
    "Amlodipine": ("amlodipine", "एमलोडिपिन"),
    "Telmisartan": ("telmisartan", "टेल्मिसार्टन"),
    "Losartan": ("losartan", "लोसार्टन"),
    "Atorvastatin": ("atorvastatin", "एटोरवास्टेटिन"),
    "Salbutamol": ("salbutamol", "asthalin", "सालबुटामोल"),
    "Montelukast": ("montelukast", "मोंटेलुकास्ट"),
    "Insulin": ("insulin", "इंसुलिन"),
    "Iron and Folic Acid": ("iron folic acid", "ifa", "आयरन"),
    "Calcium": ("calcium", "कैल्शियम"),
    "Vitamin D3": ("vitamin d", "विटामिन डी"),
    "Albendazole": ("albendazole", "एल्बेंडाज़ोल"),
    "Metronidazole": ("metronidazole", "मेट्रोनिडाज़ोल"),
    "Ciprofloxacin": ("ciprofloxacin", "सिप्रोफ्लोक्सासिन"),
    "Doxycycline": ("doxycycline", "डॉक्सीसाइक्लिन"),
}
FORMS = {"tablet": "Tab", "tab": "Tab", "capsule": "Cap", "cap": "Cap", "syrup": "Syrup",
         "injection": "Inj", "inj": "Inj", "drops": "Drops", "गोली": "Tab", "टैबलेट": "Tab",
         "सिरप": "Syrup", "कैप्सूल": "Cap", "इंजेक्शन": "Inj", "packet": "Sachet", "sachet": "Sachet"}
NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "ten": 10,
    "fourteen": 14, "fifteen": 15, "thirty": 30,
    "ek": 1, "do": 2, "teen": 3, "char": 4, "chaar": 4, "paanch": 5, "panch": 5, "saat": 7, "das": 10,
    "एक": 1, "दो": 2, "तीन": 3, "चार": 4, "पाँच": 5, "पांच": 5, "छह": 6, "सात": 7, "दस": 10,
    "पंद्रह": 15, "तीस": 30,
}
_NUM_ALT = "|".join(sorted(map(re.escape, NUMBER_WORDS), key=len, reverse=True))
NUM = rf"(\d+(?:\.\d+)?|{_NUM_ALT})"

DOSE = re.compile(r"(\d+(?:\.\d+)?)\s*(mg|mcg|ml|g|gm|iu|units?|milligrams?|मिलीग्राम|एमजी|मिली|एमएल|ग्राम)\b",
                  re.I)
DURATION = re.compile(NUM + r"\s*(days?|din|दिन|weeks?|hafte|हफ़्ते|हफ्ते|months?|mahine|महीने|महीना)(?:\s*(?:tak|तक))?",
                      re.I)
FREQUENCIES = [  # (pattern, label); first match wins
    (r"through(?:out)? the day|din bhar|दिन भर|दिनभर", "Sips through the day"),
    (r"\bsos\b|as needed|when needed|if needed|zaroorat padne par|ज़रूरत पड़ने पर|जरूरत पड़ने पर", "When needed (SOS)"),
    (r"four times|\bqid\b|char baar|chaar baar|चार बार", "Four times a day (QID)"),
    (r"three times|thrice|\btds\b|\btid\b|teen baar|तीन बार", "Three times a day (TDS)"),
    (r"twice|two times|\bbd\b|\bbid\b|do baar|दो बार|subah shaam|subah aur shaam|सुबह शाम|सुबह और शाम", "Twice a day (BD)"),
    (r"once|\bod\b|daily|ek baar|एक बार|रोज़|रोज|\broz\b|every day", "Once a day (OD)"),
]
NIGHT = r"at night|bedtime|\bhs\b|raat ko|रात को|सोते समय"
TIMING = [
    (r"after food|after meals|khane ke baad|खाने के बाद", "after food"),
    (r"before food|before meals|khane se pehle|खाने से पहले", "before food"),
    (r"before breakfast|nashte se pehle|नाश्ते से पहले", "before breakfast"),
    (r"empty stomach|khali pet|खाली पेट", "on an empty stomach"),
]
NEGATION = r"do not|don't|avoid|na len|mat lena|mat lijiye|न लें|ना लें|नहीं लेना|मत लें|बंद कर"

SECTION_CUES: list[tuple[str, str]] = [
    ("referral", r"\brefer|रेफर|higher centre|bade aspatal"),
    ("follow_up", r"follow[ -]?up|come back|review after|revisit|dobara|दोबारा|फिर से दिखा|turant dikha|तुरंत आइए|तुरंत दिखा"),
    ("assessment", r"impression|assessment|diagnosis|provisional|suspected|likely|आकलन|निदान|लगता है|lagta hai|lag raha"),
    ("investigations", r"\btests?\b|\bcbc\b|platelet|ns1|hba1c|x-?ray|ultrasound|\becg\b|urine|blood count|जांच करवा|जाँच करवा|test karwa|test karao|lft|kft|किडनी की जांच"),  # noqa: E501
    ("examination", r"on examination|examination|sugar \d+|शुगर \d+|fasting|temperature|pulse|blood pressure|\bbp\b|spo2|बीपी|वज़न|वजन|weight|chest|throat|tender|जांच में|जाँच में|संवेदना|abdomen"),  # noqa: E501
    ("advice", r"\bdrink|\brest\b|plenty of|gargle|bhaap|भाप|steam|पैदल|walk|कम करें|परहेज़|परहेज|avoid|do not|diet|fluids"),
]
SYMPTOMS = (r"fever|bukhar|बुखार|cough|khansi|खांसी|खाँसी|pain|dard|दर्द|ache|vomit|ulti|उल्टी|"
            r"प्यास|पेशाब|झनझनाहट|शुगर|sugar|headache|breath|saans|सांस|balgam|बलगम|dizz|chakkar|चक्कर|weakness|"
            r"kamzori|कमज़ोरी|rash|bleeding|since|\bse\b|(?<!\S)से(?!\S)|pehle|पिछले")


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFC", text).lower()
    text = re.sub(r"[^\w\sऀ-ॿ.]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def split_sentences(transcript: str) -> list[str]:
    parts = re.split(r"(?<=[.?!।])\s+|\n+", transcript)
    return [p.strip() for p in parts if p and p.strip()]


def to_number(token: str) -> float | None:
    token = token.strip().lower()
    if re.fullmatch(r"\d+(?:\.\d+)?", token):
        return float(token)
    return float(NUMBER_WORDS[token]) if token in NUMBER_WORDS else None


def find_drugs(sentence: str) -> list[tuple[int, str]]:
    low = sentence.lower()
    hits = []
    for canonical, names in DRUGS.items():
        for name in names:
            for m in re.finditer(rf"(?<![\wऀ-ॿ]){re.escape(name)}(?![\wऀ-ॿ])", low):
                hits.append((m.start(), canonical))
                break
    seen, ordered = set(), []
    for pos, canonical in sorted(hits):
        if canonical not in seen:
            seen.add(canonical)
            ordered.append((pos, canonical))
    return ordered


def parse_medicine(segment: str, canonical: str) -> dict[str, Any]:
    low = segment.lower()
    form = next((v for k, v in FORMS.items() if re.search(rf"(?<![\wऀ-ॿ]){re.escape(k)}(?![\wऀ-ॿ])", low)), None)
    dose = DOSE.search(segment)
    frequency = next((label for pattern, label in FREQUENCIES if re.search(pattern, low)), None)
    if re.search(NIGHT, low):
        frequency = "Once at night (HS)" if frequency in (None, "Once a day (OD)") else f"{frequency}, at night"
    duration = DURATION.search(segment)
    timing = [label for pattern, label in TIMING if re.search(pattern, low)]
    if duration:
        n = to_number(duration.group(1))
        unit = duration.group(2).lower()
        unit_en = ("day" if unit.startswith(("day", "din", "दिन")) else
                   "week" if unit.startswith(("week", "haft", "हफ़", "हफ्")) else "month")
        duration_text = f"{n:g} {unit_en}{'s' if n and n != 1 else ''}" if n else duration.group(0)
    else:
        duration_text = None
    dose_text = None
    if dose:
        unit = dose.group(2).lower()
        unit = {"milligram": "mg", "milligrams": "mg", "मिलीग्राम": "mg", "एमजी": "mg", "मिली": "ml",
                "एमएल": "ml", "ग्राम": "g", "gm": "g"}.get(unit, unit)
        dose_text = f"{dose.group(1)} {unit}"
    med = {
        "name": canonical, "form": form, "dose": dose_text, "frequency": frequency,
        "duration": duration_text, "instructions": ", ".join(timing) or None,
        "evidence": segment.strip(),
    }
    as_needed = frequency is not None and ("SOS" in frequency or "through the day" in frequency)
    med["needs_check"] = (not (dose_text or canonical == "ORS") or not frequency
                          or (not duration_text and not as_needed))
    return med


def extract_note(transcript: str) -> dict[str, Any]:
    note: dict[str, Any] = {k: [] for k in (
        "chief_complaints", "history", "examination", "assessment", "plan", "investigations",
        "advice", "follow_up")}
    note.update({"medicines": [], "referral": None, "rest_days": None})
    for sentence in split_sentences(transcript):
        if sentence.endswith("?"):
            continue  # the doctor's questions are not findings
        low = sentence.lower()
        item = {"text": sentence, "evidence": sentence}

        rest = re.search(r"rest for " + NUM + r" days?|" + NUM + r" (?:din|दिन) (?:aaram|आराम)", low)
        if rest:
            n = to_number(rest.group(1) or rest.group(2))
            if n:
                note["rest_days"] = {"days": int(n), "evidence": sentence}

        drugs = find_drugs(sentence)
        if drugs and re.search(NEGATION, low):
            note["advice"].append(item)
            continue
        if drugs:
            segments = []
            for i, (pos, canonical) in enumerate(drugs):
                end = drugs[i + 1][0] if i + 1 < len(drugs) else len(sentence)
                start = pos
                prefix = sentence[max(0, pos - 12):pos].lower()
                for form in FORMS:  # include a form word just before the name ("Tablet Paracetamol")
                    if form in prefix:
                        start = max(0, pos - 12) + prefix.rfind(form)
                        break
                segments.append((sentence[start:end].strip(" ,;"), canonical))
            meds = [parse_medicine(seg, canonical) for seg, canonical in segments]
            prescribed = [m for m in meds if m["dose"] or (m["frequency"] and m["duration"])
                          or m["name"] == "ORS"]
            if prescribed:
                note["medicines"].extend(prescribed)
                continue
            note["history"].append({"text": sentence, "evidence": sentence})  # current medication
            continue

        section = next((s for s, pattern in SECTION_CUES if re.search(pattern, low)), None)
        if section == "referral":
            m = re.search(r"refer(?:red)? (?:you |him |her |the patient )?to (.+?)(?: for (.+?))?[.।]?$", sentence, re.I)
            note["referral"] = {"to": m.group(1).strip() if m else None,
                                "reason": (m.group(2) or "").strip() or None if m else None,
                                "evidence": sentence}
            continue
        if section:
            note[section].append(item)
            continue
        if re.search(r"\bplan\b|advise|सलाह", low):
            note["plan"].append(item)
            continue
        if re.search(SYMPTOMS, low):
            (note["history"] if note["chief_complaints"] else note["chief_complaints"]).append(item)
    return note
