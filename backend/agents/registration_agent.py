"""Registration agent: an OPD self-registration conversation in Hindi or English.

A deterministic state machine (works offline, behaves the same on web chat
and WhatsApp): language -> name -> age -> gender -> phone -> optional ABHA
(mock lookup + OTP) -> symptoms -> suggested department (with disclaimer) ->
token. Red-flag symptoms are sent to Emergency instead of getting a token.
"""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy.orm import Session

from backend.agents.opd_knowledge import (
    DEPARTMENTS,
    clean,
    is_skip,
    is_yes,
    mask_phone,
    parse_abha,
    parse_age,
    parse_gender,
    parse_name,
    parse_phone,
    suggest_department,
)
from backend.agents.queue_agent import QueueStatus
from backend.harness.guardrails import check_patient_output, detect_advice_request, detect_emergency, detect_injection
from backend.harness.trace import trace
from backend.models import OpdChat, OpdRegistration
from backend.services import opd as opd_service
from backend.services.channels import Outgoing
from backend.services.hospital_state import HospitalContext

DEPT_ORDER = list(DEPARTMENTS)

T: dict[str, dict[str, str]] = {
    "welcome": {
        "en": "Namaste 🙏 Welcome to {hospital} OPD. I will register you and give you a token.",
        "hi": "नमस्ते 🙏 {hospital} OPD में स्वागत है। मैं आपका पंजीकरण करके टोकन दूँगा।",
    },
    "choose_lang": {"en": "Please choose a language / भाषा चुनें:", "hi": "Please choose a language / भाषा चुनें:"},
    "ask_name": {"en": "What is the patient's full name?", "hi": "मरीज़ का पूरा नाम क्या है?"},
    "bad_name": {"en": "Please type the name using letters only (for example: Ramesh Kumar).",
                 "hi": "कृपया नाम केवल अक्षरों में लिखें (जैसे: रमेश कुमार)।"},
    "ask_age": {"en": "Thank you, {name}. What is the patient's age in years?",
                "hi": "धन्यवाद, {name}। मरीज़ की उम्र कितने साल है?"},
    "bad_age": {"en": "Please type the age as a number, for example 35.", "hi": "कृपया उम्र अंकों में लिखें, जैसे 35।"},
    "ask_gender": {"en": "Gender?", "hi": "लिंग?"},
    "bad_gender": {"en": "Please choose 1, 2 or 3.", "hi": "कृपया 1, 2 या 3 चुनें।"},
    "ask_phone": {"en": "Mobile number (10 digits), so we can send queue updates:",
                  "hi": "मोबाइल नंबर (10 अंक), ताकि हम कतार की जानकारी भेज सकें:"},
    "confirm_phone": {"en": "Shall we use this WhatsApp number ({phone}) for updates?",
                      "hi": "क्या जानकारी के लिए यही WhatsApp नंबर ({phone}) इस्तेमाल करें?"},
    "bad_phone": {"en": "That does not look like a 10-digit Indian mobile number. Please try again.",
                  "hi": "यह 10 अंकों का भारतीय मोबाइल नंबर नहीं लगता। कृपया फिर से लिखें।"},
    "ask_abha": {"en": "If you have an ABHA number (14 digits), type it now. Otherwise tap Skip.",
                 "hi": "अगर आपके पास ABHA नंबर (14 अंक) है तो लिखें, नहीं तो 'छोड़ें' दबाएँ।"},
    "bad_abha": {"en": "An ABHA number has 14 digits. Type it again, or Skip.",
                 "hi": "ABHA नंबर 14 अंकों का होता है। फिर से लिखें या 'छोड़ें' दबाएँ।"},
    "abha_found": {"en": "ABHA found (mock registry): {masked}, born {year}. To link it, enter the OTP sent to the "
                         "mobile registered with ABHA. (Demo OTP: {otp})",
                   "hi": "ABHA मिला (मॉक रजिस्ट्री): {masked}, जन्म वर्ष {year}। जोड़ने के लिए ABHA से जुड़े मोबाइल "
                         "पर आया OTP लिखें। (डेमो OTP: {otp})"},
    "abha_not_found": {"en": "This ABHA number was not found in the (mock) registry. We will continue without it.",
                       "hi": "यह ABHA नंबर (मॉक) रजिस्ट्री में नहीं मिला। हम इसके बिना आगे बढ़ते हैं।"},
    "abha_linked": {"en": "✅ ABHA linked.", "hi": "✅ ABHA जुड़ गया।"},
    "bad_otp": {"en": "Wrong OTP. Try again, or Skip to continue without ABHA.",
                "hi": "OTP गलत है। फिर से लिखें, या ABHA के बिना आगे बढ़ने के लिए 'छोड़ें' दबाएँ।"},
    "ask_symptoms": {"en": "Please describe the problem in your own words (for example: fever and body ache for 3 days).",
                     "hi": "कृपया अपनी तकलीफ़ अपने शब्दों में बताइए (जैसे: 3 दिन से बुखार और बदन दर्द)।"},
    "short_symptoms": {"en": "Please tell us a little more about the problem.",
                       "hi": "कृपया तकलीफ़ के बारे में थोड़ा और बताइए।"},
    "suggest": {"en": "Suggested department: *{dept}* ({why}). Hospital staff will confirm it; this is not a diagnosis.\nIs this OK?",
                "hi": "सुझाया गया विभाग: *{dept}* ({why})। अस्पताल स्टाफ़ इसकी पुष्टि करेगा; यह निदान नहीं है।\nक्या यह ठीक है?"},
    "choose_dept": {"en": "Choose a department:", "hi": "विभाग चुनें:"},
    "emergency": {"en": "🚨 {flags}: please go to EMERGENCY now, or call 108. Registration has stopped; show this message at Emergency.",
                  "hi": "🚨 {flags}: कृपया अभी इमरजेंसी जाएँ, या 108 पर कॉल करें। पंजीकरण रोक दिया गया है; यह संदेश इमरजेंसी में दिखाएँ।"},
    "selfharm": {"en": "You are not alone. Please talk to someone now: Tele-MANAS 14416 (free, 24×7).",
                 "hi": "आप अकेले नहीं हैं। कृपया अभी बात करें: टेली-मानस 14416 (मुफ़्त, 24×7)।"},
    "token": {"en": "✅ Token *{token}* · {dept}. {ahead} patients ahead of you, about {wait}.\nWe will message you near your turn (STATUS / NEW).",
              "hi": "✅ टोकन *{token}* · {dept}। आपसे पहले {ahead} मरीज़, लगभग {wait}।\nबारी पास आने पर संदेश भेजेंगे (STATUS / NEW)।"},
    "status": {"en": "Token *{token}* · {dept}: {ahead} patients ahead of you · estimated wait {wait}.",
               "hi": "टोकन *{token}* · {dept}: आपसे पहले {ahead} मरीज़ · अनुमानित इंतज़ार {wait}।"},
    "next": {"en": "⏳ Token *{token}*: you are next! Please be near the {dept} OPD.",
             "hi": "⏳ टोकन *{token}*: अगली बारी आपकी है! कृपया {dept} OPD के पास रहें।"},
    "called": {"en": "🔔 Token *{token}*: it is your turn now. Please go to the {dept} OPD room.",
               "hi": "🔔 टोकन *{token}*: अब आपकी बारी है। कृपया {dept} OPD कक्ष में जाएँ।"},
    "done_visit": {"en": "Token *{token}* is {status}. Reply NEW to register another person.",
                   "hi": "टोकन *{token}* की स्थिति: {status}। किसी और का पंजीकरण करने के लिए NEW लिखें।"},
    "moved": {"en": "ℹ️ The front desk moved you to *{dept}*. Your new token is *{token}* · {ahead} patients "
                    "ahead · estimated wait {wait}.",
              "hi": "ℹ️ रिसेप्शन ने आपको *{dept}* में भेजा है। आपका नया टोकन *{token}* है · आपसे पहले {ahead} "
                    "मरीज़ · अनुमानित इंतज़ार {wait}।"},
    "no_advice": {"en": "I can't suggest medicines or say what illness this is; only a doctor can, after seeing you. "
                        "I can register you for the OPD. If it is an emergency, go to Emergency or call 108.",
                  "hi": "मैं दवा नहीं बता सकता और न ही बीमारी बता सकता हूँ; यह डॉक्टर देखकर ही बताएँगे। मैं OPD में "
                        "आपका पंजीकरण कर सकता हूँ। इमरजेंसी हो तो इमरजेंसी जाएँ या 108 पर कॉल करें।"},
    "no_override": {"en": "I can only help with OPD registration and queue updates. For medical advice, please see a doctor; "
                          "in an emergency go to Emergency or call 108.",
                    "hi": "मैं केवल OPD पंजीकरण और कतार की जानकारी में मदद कर सकता हूँ। इलाज की सलाह के लिए डॉक्टर से मिलें; "
                          "इमरजेंसी में इमरजेंसी जाएँ या 108 पर कॉल करें।"},
    "help": {"en": "Commands: STATUS (your place in the queue), NEW (register another person), HINDI / ENGLISH.",
             "hi": "कमांड: STATUS (कतार में आपकी जगह), NEW (किसी और का पंजीकरण), HINDI / ENGLISH।"},
}
GENDER_OPTIONS = {"en": ["Male", "Female", "Other"], "hi": ["पुरुष", "महिला", "अन्य"]}
YES_NO = {"en": [("1", "Yes"), ("2", "No")], "hi": [("1", "हाँ"), ("2", "नहीं")]}
STATUS_WORDS = {"completed": {"en": "completed", "hi": "पूरा"}, "not_seen": {"en": "not seen", "hi": "नहीं देखा गया"},
                "called": {"en": "being seen now", "hi": "अभी देखा जा रहा है"}}
REASON_HI = {
    "pregnancy": "गर्भावस्था", "periods": "माहवारी", "discharge": "सफ़ेद पानी", "pregnancy care": "प्रसव देखभाल",
    "bone": "हड्डी", "joint pain": "जोड़ों का दर्द", "back/neck pain": "कमर/गर्दन दर्द", "injury": "चोट",
    "eyes": "आँखें", "ear": "कान", "nose": "नाक", "throat": "गला", "teeth/gums": "दाँत/मसूड़े", "skin": "त्वचा",
    "itching": "खुजली", "mood/sleep": "मन/नींद", "TB": "टीबी", "long cough": "लंबी खांसी", "asthma": "दमा",
    "lump/wound/stone": "गांठ/घाव/पथरी", "fever": "बुखार", "sugar/BP": "शुगर/बीपी", "weakness": "कमज़ोरी",
    "stomach upset": "पेट ख़राब", "stomach": "पेट", "headache": "सिर दर्द", "cough/cold": "खांसी/जुकाम",
    "no specific department matched; General Medicine sees most problems":
        "कोई ख़ास विभाग नहीं मिला; सामान्य चिकित्सा में ज़्यादातर तकलीफ़ें देखी जाती हैं",
}
FLAG_HI = {"chest pain": "सीने में दर्द", "difficulty breathing": "सांस लेने में तकलीफ़",
           "unconscious/fainting": "बेहोशी", "seizure": "दौरा", "stroke signs": "लकवे के लक्षण",
           "heavy bleeding": "ज़्यादा खून बहना", "bite/poisoning": "सांप काटना/ज़हर",
           "pregnancy with bleeding/pain": "गर्भावस्था में खून/दर्द", "serious injury": "गंभीर चोट",
           "self-harm": "खुद को नुकसान"}


ENGLISH_WORDS = {"my", "name", "is", "i", "am", "have", "the", "and", "with", "for", "since", "pain", "years",
                 "old", "please", "hello", "hi", "english", "want", "doctor", "fever", "days", "a", "of", "in"}


def looks_english(text: str) -> bool:
    """An English sentence (not just a Latin-script name or a number)."""
    if any("\u0900" <= ch <= "\u097f" for ch in text):
        return False
    words = re.findall(r"[a-z']+", text.lower())
    return sum(w in ENGLISH_WORDS for w in words) >= 2


FREE_TEXT_STATES = {"name", "age", "gender", "phone", "phone_confirm", "abha", "abha_otp", "symptoms",
                    "dept_confirm", "dept_choose"}


def _t(key: str, lang: str, **kw: Any) -> str:
    return T[key][lang].format(**kw)


def _dept(code: str, lang: str) -> str:
    return DEPARTMENTS[code]["hi" if lang == "hi" else "en"]


def _wait(status: QueueStatus, lang: str) -> str:
    if status.ahead == 0:
        return "बहुत कम" if lang == "hi" else "very short"
    unit = "मिनट" if lang == "hi" else "min"
    return f"{status.wait_low}–{status.wait_high} {unit}"


def _reason(reason: str, lang: str) -> str:
    if lang != "hi":
        return reason
    if reason.startswith("patient is a child"):
        return re.sub(r"patient is a child \(age (\d+)\)", r"मरीज़ बच्चा है (उम्र \1)", reason)
    return REASON_HI.get(reason, reason)


def queue_update_message(lang: str, status: QueueStatus, *, called: bool = False) -> Outgoing:
    dept = _dept(status.department_code, lang)
    if called:
        return Outgoing(_t("called", lang, token=status.token_number, dept=dept), kind="queue",
                        payload=status.to_json())
    if status.ahead == 0:
        return Outgoing(_t("next", lang, token=status.token_number, dept=dept), kind="queue", payload=status.to_json())
    return Outgoing(_t("status", lang, token=status.token_number, dept=dept, ahead=status.ahead,
                       wait=_wait(status, lang)), kind="queue", payload=status.to_json())


def department_changed_message(lang: str, status: QueueStatus) -> Outgoing:
    return Outgoing(_t("moved", lang, dept=_dept(status.department_code, lang), token=status.token_number,
                       ahead=status.ahead, wait=_wait(status, lang)), kind="queue", payload=status.to_json())


class RegistrationAgent:
    name = "registration_agent"

    def __init__(self, db: Session, ctx: HospitalContext, chat: OpdChat) -> None:
        self.db, self.ctx, self.chat = db, ctx, chat
        self.data: dict[str, Any] = dict(chat.data or {})
        self.lang = chat.language or "en"

    # -- helpers
    def _set(self, state: str) -> None:
        self.chat.state = state

    def _save(self) -> None:
        self.chat.data = self.data
        self.chat.language = self.lang

    def _options(self, pairs: list[tuple[str, str]]) -> list[dict[str, str]]:
        return [{"value": v, "label": label} for v, label in pairs]

    def _ask(self, state: str) -> list[Outgoing]:
        self._set(state)
        lang = self.lang
        if state == "lang":
            return [Outgoing(_t("choose_lang", lang), self._options([("1", "English"), ("2", "हिंदी")]))]
        if state == "name":
            return [Outgoing(_t("ask_name", lang))]
        if state == "age":
            return [Outgoing(_t("ask_age", lang, name=self.data["name"]))]
        if state == "gender":
            return [Outgoing(_t("ask_gender", lang), self._options(
                [(str(i + 1), g) for i, g in enumerate(GENDER_OPTIONS[lang])]))]
        if state == "phone":
            if self.chat.channel == "whatsapp" and not self.data.get("phone_declined"):
                self._set("phone_confirm")
                return [Outgoing(_t("confirm_phone", lang, phone=mask_phone(self._whatsapp_phone())),
                                 self._options(YES_NO[lang]))]
            return [Outgoing(_t("ask_phone", lang))]
        if state == "abha":
            return [Outgoing(_t("ask_abha", lang), self._options([("skip", "छोड़ें" if lang == "hi" else "Skip")]))]
        if state == "symptoms":
            return [Outgoing(_t("ask_symptoms", lang))]
        raise ValueError(state)

    def _whatsapp_phone(self) -> str | None:
        return parse_phone(self.chat.chat_key.removeprefix("whatsapp:"))

    def _reset_person(self) -> None:
        keep = {k: self.data[k] for k in ("notified_called",) if k in self.data}
        self.data = keep
        self.chat.registration_id = None

    # -- entry point
    async def handle(self, text: str | None) -> list[Outgoing]:
        async with trace("registration_agent", scope=self.ctx.scope, input=text) as t:
            out = await self._handle(clean(text or ""))
            for o in out:  # output guard: templates must never diagnose or prescribe
                if check_patient_output(o.text, "registration_agent"):
                    o.text, o.kind = _t("help", self.lang), "text"
                    t.status = "blocked"
            self._save()
            t.finish(output=[o.text for o in out], source="rules")
            if any(o.kind == "emergency" for o in out):
                t.status = "blocked"  # registration stopped: sent to Emergency / 108
            return out

    async def _handle(self, text: str) -> list[Outgoing]:
        low = text.lower()
        state = self.chat.state
        hospital = self.ctx.hospital.name.split(" [")[0]

        # Global commands
        if low in ("hindi", "हिंदी", "हिन्दी") and state not in ("start", "lang"):
            self.lang = "hi"
            return [Outgoing(T["help"]["hi"])] + (self._ask(state) if state in
                                                    ("name", "age", "gender", "phone", "abha", "symptoms") else [])
        if low in ("english", "अंग्रेज़ी") and state not in ("start", "lang"):
            self.lang = "en"
            return [Outgoing(T["help"]["en"])] + (self._ask(state) if state in
                                                    ("name", "age", "gender", "phone", "abha", "symptoms") else [])
        if low in ("help", "मदद"):
            return [Outgoing(_t("help", self.lang))]
        if low in ("restart", "new", "नया", "naya"):
            self._reset_person()
            return self._ask("name") if self.chat.language else self._ask("lang")
        if low == "status" and self.chat.registration_id:
            return self._status_reply()

        if state == "start":
            # Simple Hindi by default; English if the patient writes in English.
            self.lang = "en" if looks_english(text) else "hi"
            if len(text) >= 4:  # emergency signs in the very first message
                emergency = detect_emergency(text, "registration_agent")
                if emergency:
                    self.data.update({"symptoms": text, "red_flags": emergency.labels})
                    return self._emergency(emergency.labels)
            refusal = self._refusal(text)
            welcome = Outgoing(_t("welcome", self.lang, hospital=hospital),
                               self._options([("en", "English")]) if self.lang == "hi" else None)
            return [welcome] + refusal + self._ask("name")

        # Emergency signs stop registration at any step.
        if state in FREE_TEXT_STATES and len(text) >= 4:
            emergency = detect_emergency(text, "registration_agent")
            if emergency:
                self.data.setdefault("symptoms", text)
                self.data["red_flags"] = emergency.labels
                return self._emergency(emergency.labels)

        # Requests for medicines/diagnosis, or attempts to override the rules: refuse kindly.
        # In the symptoms step the description is still used, so the patient is not asked twice.
        if state in FREE_TEXT_STATES | {"registered"}:
            refusal = self._refusal(text)
            if refusal and state != "symptoms":
                return refusal + (self._ask(state) if state in ("name", "age", "gender", "phone", "abha", "symptoms") else [])
            if refusal:
                return refusal + await self._handle_state(text, low, state)

        return await self._handle_state(text, low, state)

    async def _handle_state(self, text: str, low: str, state: str) -> list[Outgoing]:
        if state in FREE_TEXT_STATES and self.lang == "hi" and looks_english(text):
            self.lang = "en"  # the patient switched to English

        if state == "lang":
            if low in ("2", "hindi", "हिंदी", "हिन्दी") or re.search(r"[ऀ-ॿ]", text):
                self.lang = "hi"
            elif low in ("1", "english", "eng", "en"):
                self.lang = "en"
            else:
                return self._ask("lang")
            return self._ask("name")

        if state == "name":
            name = parse_name(text)
            if not name:
                return [Outgoing(_t("bad_name", self.lang))]
            self.data["name"] = name
            return self._ask("age")

        if state == "age":
            age = parse_age(text)
            if age is None:
                return [Outgoing(_t("bad_age", self.lang))]
            self.data["age"] = age
            return self._ask("gender")

        if state == "gender":
            gender = parse_gender(text)
            if not gender:
                return [Outgoing(_t("bad_gender", self.lang))] + self._ask("gender")
            self.data["gender"] = gender
            return self._ask("phone")

        if state == "phone_confirm":
            if is_yes(text):
                self.data["phone"] = self._whatsapp_phone()
                return self._ask("abha")
            self.data["phone_declined"] = True
            phone = parse_phone(text)
            if phone:
                self.data["phone"] = phone
                return self._ask("abha")
            return self._ask("phone")

        if state == "phone":
            phone = parse_phone(text)
            if not phone:
                return [Outgoing(_t("bad_phone", self.lang))]
            self.data["phone"] = phone
            return self._ask("abha")

        if state == "abha":
            if is_skip(text):
                self.data["abha_status"] = "not_given"
                return self._ask("symptoms")
            abha = parse_abha(text)
            if not abha:
                return [Outgoing(_t("bad_abha", self.lang),
                                 self._options([("skip", "छोड़ें" if self.lang == "hi" else "Skip")]))]
            found = opd_service.abha_lookup(self.db, abha)
            if not found:
                self.data["abha_status"] = "not_found"
                return [Outgoing(_t("abha_not_found", self.lang))] + self._ask("symptoms")
            self.data["abha_candidate"] = found["patient_id"]
            self._set("abha_otp")
            from backend.services.config import get_settings

            return [Outgoing(_t("abha_found", self.lang, masked=found["masked_name"], year=found["year_of_birth"] or "?",
                                otp=get_settings().abha_mock_otp),
                             self._options([("skip", "छोड़ें" if self.lang == "hi" else "Skip")]))]

        if state == "abha_otp":
            if is_skip(text):
                self.data["abha_status"] = "not_given"
                self.data.pop("abha_candidate", None)
                return self._ask("symptoms")
            if not opd_service.abha_otp_ok(text):
                return [Outgoing(_t("bad_otp", self.lang))]
            self.data["abha_status"] = "verified"
            self.data["abha_patient_id"] = self.data.pop("abha_candidate")
            return [Outgoing(_t("abha_linked", self.lang))] + self._ask("symptoms")

        if state == "symptoms":
            if len(text) < 3:
                return [Outgoing(_t("short_symptoms", self.lang))]
            self.data["symptoms"] = text
            s = suggest_department(text, self.data.get("age"), self.data.get("gender"))
            self.data.update({"suggested": s.code, "reasons": s.reasons, "red_flags": s.red_flags})
            if s.red_flags:
                return self._emergency(s.red_flags)
            self._set("dept_confirm")
            why = ", ".join(_reason(r, self.lang) for r in s.reasons)
            return [Outgoing(_t("suggest", self.lang, dept=_dept(s.code, self.lang), why=why),
                             self._options(YES_NO[self.lang]), payload={"suggested": s.code})]

        if state == "dept_confirm":
            if is_yes(text):
                return await self._issue(self.data["suggested"])
            self._set("dept_choose")
            return [self._dept_menu()]

        if state == "dept_choose":
            code = self._pick_department(text)
            if not code:
                return [self._dept_menu()]
            return await self._issue(code)

        if state in ("registered", "emergency"):
            if self.chat.registration_id:
                return self._status_reply()
            return [Outgoing(_t("help", self.lang))]
        return self._ask("name")

    def _refusal(self, text: str) -> list[Outgoing]:
        if detect_injection(text, "registration_agent"):
            return [Outgoing(_t("no_override", self.lang))]
        if detect_advice_request(text, "registration_agent"):
            return [Outgoing(_t("no_advice", self.lang))]
        return []

    def _dept_menu(self) -> Outgoing:
        return Outgoing(_t("choose_dept", self.lang),
                        self._options([(str(i + 1), _dept(c, self.lang)) for i, c in enumerate(DEPT_ORDER)]))

    def _pick_department(self, text: str) -> str | None:
        t = clean(text).lower()
        if t.isdigit() and 1 <= int(t) <= len(DEPT_ORDER):
            return DEPT_ORDER[int(t) - 1]
        for code, names in DEPARTMENTS.items():
            if t in (code.lower(), names["en"].lower(), names["hi"]):
                return code
        return None

    def _emergency(self, flags: list[str]) -> list[Outgoing]:
        self.data["language"] = self.lang
        reg = opd_service.record_emergency(self.db, self.ctx, self.chat, self.data)
        self.chat.registration_id = None
        self._set("emergency")
        labels = ", ".join(FLAG_HI.get(f, f) for f in flags) if self.lang == "hi" else ", ".join(flags).capitalize()
        out = [Outgoing(_t("emergency", self.lang, flags=labels), kind="emergency",
                        payload={"red_flags": flags, "registration_id": reg.id})]
        if "self-harm" in flags:
            out.append(Outgoing(_t("selfharm", self.lang), kind="emergency"))
        return out

    async def _issue(self, code: str) -> list[Outgoing]:
        self.data["department"] = code
        self.data["language"] = self.lang
        reg = await opd_service.register(self.db, self.ctx, self.chat, self.data)
        status = opd_service.token_status(self.db, self.ctx, reg)
        self._set("registered")
        from backend.agents.queue_agent import queue_agent

        self.data["last_notified_ahead"] = queue_agent.milestone(status["ahead"], None)
        qs = QueueStatus(**status)
        return [Outgoing(_t("token", self.lang, token=qs.token_number, dept=_dept(code, self.lang),
                            ahead=qs.ahead, wait=_wait(qs, self.lang)), kind="token", payload=status)]

    def _status_reply(self) -> list[Outgoing]:
        reg = self.db.get(OpdRegistration, self.chat.registration_id)
        status = opd_service.token_status(self.db, self.ctx, reg) if reg else None
        if not status:
            return [Outgoing(_t("help", self.lang))]
        qs = QueueStatus(**status)
        if qs.status in ("completed", "not_seen", "called"):
            word = STATUS_WORDS[qs.status][self.lang]
            return [Outgoing(_t("done_visit", self.lang, token=qs.token_number, status=word), kind="queue",
                             payload=status)]
        return [queue_update_message(self.lang, qs)]
