"""Scribe sessions: consent, transcription, AI draft, edits, signature, time saved."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from statistics import median
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from backend.agents.bed_agent import IST, as_utc
from backend.agents.prompts import UNCLEAR
from backend.agents.scribe_agent import (
    DOCUMENT_KINDS,
    DOCUMENT_TITLES,
    LIST_SECTIONS,
    ScribeAgent,
    placeholders,
    render_note,
)
from backend.harness.approval import ApprovalDenied, authorize
from backend.models import (
    ClinicalNote,
    Encounter,
    Hospital,
    OpdRegistration,
    OpdToken,
    Patient,
    ScribeSession,
    User,
)
from backend.services.audit import record_audit
from backend.services.config import get_settings
from backend.services.opd import registration_json
from backend.services.transcription import Transcriber

SAMPLES_DIR = Path(__file__).resolve().parents[2] / "data" / "scribe_samples"
CONSENT_TEXT = {
    "en": ("The patient (or their guardian) has been told that this consultation will be recorded "
           "to help write the clinical note, and has agreed. The audio is transcribed and then deleted; "
           "the note is a draft until I review and sign it."),
    "hi": ("मरीज़ (या उनके अभिभावक) को बताया गया है कि नोट लिखने में मदद के लिए इस परामर्श को रिकॉर्ड "
           "किया जाएगा, और उन्होंने सहमति दी है। ऑडियो का लिखित रूप बनाकर उसे हटा दिया जाता है; "
           "मेरे जाँचने और हस्ताक्षर करने तक नोट केवल ड्राफ़्ट है।"),
}


class ScribeError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def now() -> datetime:
    return datetime.now(UTC)


# ---------------------------------------------------------------- samples
def samples() -> list[dict[str, Any]]:
    meta = json.loads((SAMPLES_DIR / "samples.json").read_text(encoding="utf-8"))
    out = []
    for s in meta["samples"]:
        out.append({"id": s["id"], "title": s["title"], "language": s["language"],
                    "patient": s["patient"], "has_audio": (SAMPLES_DIR / f"{s['id']}.wav").exists(),
                    "transcript": (SAMPLES_DIR / f"{s['id']}.txt").read_text(encoding="utf-8").strip()})
    return out


def sample_audio_path(sample_id: str) -> Path:
    if sample_id not in {s["id"] for s in samples()}:
        raise ScribeError(404, "Unknown sample")
    return SAMPLES_DIR / f"{sample_id}.wav"


# --------------------------------------------------------------- sessions
def _session(db: Session, session_id: int, user: User) -> ScribeSession:
    s = db.get(ScribeSession, session_id)
    if s is None:
        raise ScribeError(404, "Session not found")
    if s.doctor_user_id != user.id:
        raise ScribeError(403, "Only the doctor who started this session can use it")
    return s


def _editable(s: ScribeSession) -> None:
    if s.status in ("signed", "discarded"):
        raise ScribeError(409, f"Session is {s.status}")


def serialize(db: Session, s: ScribeSession) -> dict[str, Any]:
    return {
        "id": s.id, "status": s.status, "encounter": _encounter_info(db, s.encounter_id),
        "language_hint": s.language_hint, "sample_id": s.sample_id,
        "consent_at": as_utc(s.consent_at).isoformat(), "started_at": as_utc(s.started_at).isoformat(),
        "transcript": s.transcript, "transcript_source": s.transcript_source,
        "detected_language": s.detected_language, "audio_seconds": s.audio_seconds,
        "note": s.note, "note_source": s.note_source, "warnings": s.warnings or [],
        "documents": s.documents or {},
        "signed_at": as_utc(s.signed_at).isoformat() if s.signed_at else None,
        "start_to_sign_seconds": s.start_to_sign_seconds, "signed_note_id": s.signed_note_id,
        "edits_count": s.edits_count,
        "review_required": s.status != "signed",
    }


def start(db: Session, user: User, *, consent: bool, language: str, encounter_id: int | None,
          language_hint: str, sample_id: str | None) -> ScribeSession:
    if not consent:
        raise ScribeError(422, "Patient consent is required before recording")
    if encounter_id is not None and db.get(Encounter, encounter_id) is None:
        raise ScribeError(404, "Encounter not found")
    t = now()
    s = ScribeSession(doctor_user_id=user.id, encounter_id=encounter_id, status="started",
                      consent_given=True, consent_text=CONSENT_TEXT.get(language, CONSENT_TEXT["en"]),
                      consent_at=t, started_at=t, language_hint=language_hint, sample_id=sample_id,
                      warnings=[], documents={})
    db.add(s)
    db.flush()
    record_audit(db, actor_type="human", actor_user_id=user.id, action="scribe.consent_recorded",
                 entity_type="scribe_session", entity_id=s.id,
                 details={"encounter_id": encounter_id, "consent_language": language, "sample_id": sample_id})
    db.commit()
    return s


async def transcribe_audio(db: Session, s: ScribeSession, audio: bytes, filename: str,
                           content_type: str | None, transcriber: Transcriber | None = None) -> ScribeSession:
    _editable(s)
    from backend.services.transcription import TranscriptionUnavailable

    try:
        result = await (transcriber or Transcriber()).transcribe(audio, filename, content_type, s.language_hint)
    except TranscriptionUnavailable as exc:
        raise ScribeError(503, str(exc)) from exc
    except ValueError as exc:
        raise ScribeError(422, str(exc)) from exc
    # The audio bytes go out of scope here; they are never written to disk or the database.
    s.transcript, s.transcript_source = result.text, result.source
    s.detected_language, s.audio_seconds = result.language, result.duration_seconds
    s.status = "transcribed"
    record_audit(db, actor_type="system", action="scribe.transcribed", entity_type="scribe_session",
                 entity_id=s.id, details={"source": result.source, "language": result.language,
                                          "audio_seconds": result.duration_seconds, "audio_stored": False})
    db.commit()
    return s


def set_transcript(db: Session, s: ScribeSession, text: str, source: str) -> ScribeSession:
    _editable(s)
    if not text.strip():
        raise ScribeError(422, "Transcript is empty")
    if source == "sample_reference":
        ref = {x["id"]: x["transcript"] for x in samples()}.get(s.sample_id or "")
        if ref is None:
            raise ScribeError(422, "This session was not started from a sample")
        text = ref
    s.transcript, s.transcript_source, s.status = text.strip(), source, "transcribed"
    record_audit(db, actor_type="human", action="scribe.transcript_set", entity_type="scribe_session",
                 entity_id=s.id, actor_user_id=s.doctor_user_id, details={"source": source})
    db.commit()
    return s


async def draft_note(db: Session, s: ScribeSession, agent: ScribeAgent | None = None) -> ScribeSession:
    _editable(s)
    if not s.transcript:
        raise ScribeError(409, "Transcribe the consultation first")
    note, source, warnings = await (agent or ScribeAgent()).structure(s.transcript)
    s.ai_note, s.note, s.note_source, s.warnings = note, note, source, warnings
    s.documents = {}
    s.status = "drafted"
    record_audit(db, actor_type="agent", action="scribe.note_drafted", entity_type="scribe_session",
                 entity_id=s.id, details={"agent": ScribeAgent.name, "source": source,
                                          "warnings": len(warnings),
                                          "medicines": len(note.get("medicines") or [])})
    db.commit()
    return s


def save_draft(db: Session, s: ScribeSession, *, note: dict | None, documents: dict | None,
               encounter_id: int | None) -> ScribeSession:
    _editable(s)
    if note is not None:
        s.note = note
    if documents is not None:
        docs = dict(s.documents or {})
        for kind, text in documents.items():
            if kind not in DOCUMENT_KINDS:
                raise ScribeError(422, f"Unknown document {kind}")
            if text is None:
                docs.pop(kind, None)
            else:
                prev = docs.get(kind, {})
                docs[kind] = {**prev, "text": text, "edited": text != prev.get("generated_text")}
        s.documents = docs
    if encounter_id is not None:
        if db.get(Encounter, encounter_id) is None:
            raise ScribeError(404, "Encounter not found")
        s.encounter_id = encounter_id
    db.commit()
    return s


def draft_document(db: Session, s: ScribeSession, kind: str, user: User,
                   registration_no: str | None) -> ScribeSession:
    _editable(s)
    if kind not in DOCUMENT_KINDS:
        raise ScribeError(404, f"Unknown document {kind}")
    if not s.note:
        raise ScribeError(409, "Draft the note first")
    text = ScribeAgent().draft(kind, s.note, _document_context(db, s, user, registration_no))
    docs = dict(s.documents or {})
    docs[kind] = {"text": text, "generated_text": text, "edited": False, "title": DOCUMENT_TITLES[kind],
                  "generated_at": now().isoformat()}
    s.documents = docs
    db.commit()
    return s


async def sign(db: Session, s: ScribeSession, user: User, *, note: dict, documents: dict[str, str],
               encounter_id: int | None) -> ScribeSession:
    _editable(s)
    try:
        authorize("scribe.sign", user, entity=f"scribe_session:{s.id}")
    except ApprovalDenied as exc:
        raise ScribeError(403, str(exc)) from exc
    if s.status not in ("drafted", "transcribed"):
        raise ScribeError(409, "Nothing to sign yet")
    if encounter_id is not None:
        s.encounter_id = encounter_id
    enc = db.get(Encounter, s.encounter_id) if s.encounter_id else None
    if enc is None:
        raise ScribeError(422, "Select the patient's encounter before signing")
    if not any(note.get(k) for k in LIST_SECTIONS) and not note.get("medicines"):
        raise ScribeError(422, "The note is empty")
    if UNCLEAR in json.dumps(note, ensure_ascii=False):
        raise ScribeError(422, "Resolve every item marked “[unclear – please verify]” before signing")
    for kind, text in documents.items():
        if kind not in DOCUMENT_KINDS:
            raise ScribeError(422, f"Unknown document {kind}")
        left = placeholders(text)
        if left:
            raise ScribeError(422, f"{DOCUMENT_TITLES[kind]} still has blanks to fill: {', '.join(left[:5])}")

    t = now()
    main = ClinicalNote(encounter_id=enc.id, author_user_id=user.id, note_type="consultation",
                        content=render_note(note), source="ai_scribe", approval_status="signed")
    db.add(main)
    db.flush()
    for kind, text in documents.items():
        db.add(ClinicalNote(encounter_id=enc.id, author_user_id=user.id, note_type=kind, content=text,
                            source="ai_scribe", approval_status="signed"))
    edits = _count_edits(s.ai_note or {}, note) + sum(
        1 for kind, text in documents.items() if text != (s.documents or {}).get(kind, {}).get("generated_text"))
    docs = dict(s.documents or {})
    for kind in list(docs):
        if kind not in documents:
            docs.pop(kind)  # drafts the doctor chose not to sign are discarded
    for kind, text in documents.items():
        docs[kind] = {**docs.get(kind, {}), "text": text, "signed": True}
    s.note, s.documents = note, docs
    s.status, s.signed_at, s.signed_note_id = "signed", t, main.id
    s.start_to_sign_seconds = round((t - as_utc(s.started_at)).total_seconds(), 1)
    s.edits_count = edits
    record_audit(db, actor_type="human", actor_user_id=user.id, action="scribe.signed",
                 entity_type="scribe_session", entity_id=s.id, details={
                     "encounter_id": enc.id, "clinical_note_id": main.id, "documents": sorted(documents),
                     "start_to_sign_seconds": s.start_to_sign_seconds, "edits": edits,
                     "note_source": s.note_source, "transcript_source": s.transcript_source})
    if enc.type == "opd":
        # The OPD visit is done: close the token and tell the patient's chat.
        from backend.services.hospital_state import context_for
        from backend.services.opd import complete_for_encounter

        await complete_for_encounter(db, context_for(db, db.get(Hospital, enc.hospital_id)), enc.id)
    db.commit()
    return s


def discard(db: Session, s: ScribeSession, user: User) -> ScribeSession:
    _editable(s)
    s.status = "discarded"
    record_audit(db, actor_type="human", actor_user_id=user.id, action="scribe.discarded",
                 entity_type="scribe_session", entity_id=s.id, details={})
    db.commit()
    return s


def _count_edits(ai: dict, final: dict) -> int:
    changes = 0
    for key in set(ai) | set(final):
        a, b = ai.get(key), final.get(key)
        if isinstance(a, list) or isinstance(b, list):
            a_texts = [json.dumps({k: v for k, v in (x or {}).items() if k != "evidence"}, sort_keys=True)
                       for x in a or []]
            b_texts = [json.dumps({k: v for k, v in (x or {}).items() if k != "evidence"}, sort_keys=True)
                       for x in b or []]
            changes += len(set(a_texts) ^ set(b_texts))
        elif json.dumps(a, sort_keys=True) != json.dumps(b, sort_keys=True):
            changes += 1
    return changes


# --------------------------------------------------------------- context
def _encounter_info(db: Session, encounter_id: int | None) -> dict[str, Any] | None:
    if not encounter_id:
        return None
    e = db.get(Encounter, encounter_id)
    if e is None:
        return None
    p = db.get(Patient, e.patient_id)
    token = db.scalar(select(OpdToken).where(OpdToken.encounter_id == e.id))
    reg = db.scalar(select(OpdRegistration).where(OpdRegistration.encounter_id == e.id))
    return {"id": e.id, "type": e.type, "status": e.status, "started_at": as_utc(e.started_at).isoformat(),
            "token": token.token_number if token else None,
            "token_status": token.status if token else None,
            "registration": registration_json(reg) if reg else None,
            "patient": {"id": p.id, "name": p.full_name, "sex": p.sex, "age": _age(p.date_of_birth),
                        "abha_id": p.abha_id} if p else None}


def _age(dob: str | None) -> int | None:
    if not dob:
        return None
    born, today = date.fromisoformat(dob), datetime.now(IST).date()
    return today.year - born.year - ((today.month, today.day) < (born.month, born.day))


def _document_context(db: Session, s: ScribeSession, user: User, registration_no: str | None) -> dict[str, Any]:
    today = datetime.now(IST).date()
    info = _encounter_info(db, s.encounter_id)
    enc = db.get(Encounter, s.encounter_id) if s.encounter_id else None
    hospital = db.get(Hospital, enc.hospital_id) if enc else None
    label = None
    if info:
        label = {"opd": "OPD", "ed": "Emergency", "ipd": "Inpatient"}[info["type"]] + (
            f" token {info['token']}" if info["token"] else f" encounter #{info['id']}")
    return {
        "hospital": hospital.name.split(" [")[0] if hospital else None,
        "patient": info["patient"] if info else None,
        "doctor": user.full_name.removeprefix("Dr ").removeprefix("Dr. "),
        "registration_no": registration_no,
        "date": f"{today:%d %b %Y}", "iso_date": today.isoformat(),
        "encounter_label": label,
        "admitted_on": f"{as_utc(enc.started_at).astimezone(IST):%d %b %Y}" if enc and enc.type == "ipd" else None,
    }


def search_encounters(db: Session, hospital_id: int, q: str | None, limit: int = 25) -> list[dict[str, Any]]:
    query = (select(Encounter, Patient).join(Patient, Patient.id == Encounter.patient_id)
             .where(Encounter.hospital_id == hospital_id))
    if q:
        like = f"%{q.strip()}%"
        token_ids = select(OpdToken.encounter_id).where(OpdToken.token_number.ilike(like))
        query = query.where(or_(Patient.full_name.ilike(like), Encounter.id.in_(token_ids)))
    rows = db.execute(query.order_by(Encounter.ended_at.is_not(None), Encounter.started_at.desc())
                      .limit(limit)).all()
    return [_encounter_info(db, e.id) for e, _ in rows]


# ------------------------------------------------------------------ stats
def stats(db: Session, user: User) -> dict[str, Any]:
    settings = get_settings()
    q = select(ScribeSession).where(ScribeSession.status == "signed")
    if user.role != "admin":
        q = q.where(ScribeSession.doctor_user_id == user.id)
    signed = list(db.scalars(q))
    durations = [s.start_to_sign_seconds / 60 for s in signed if s.start_to_sign_seconds]
    saved = 0.0
    for s in signed:
        manual = settings.scribe_manual_note_minutes + settings.scribe_manual_document_minutes * len(
            [k for k in (s.documents or {}) if k in DOCUMENT_KINDS])
        saved += max(0.0, manual - (s.start_to_sign_seconds or 0) / 60)
    since = now() - timedelta(days=7)
    return {
        "signed_notes": len(signed),
        "signed_last_7_days": sum(1 for s in signed if s.signed_at and as_utc(s.signed_at) >= since),
        "median_start_to_sign_minutes": round(median(durations), 1) if durations else None,
        "total_start_to_sign_minutes": round(sum(durations), 1),
        "estimated_minutes_saved": round(saved, 1),
        "estimate_basis": (f"Manual writing assumed at {settings.scribe_manual_note_minutes:g} min per note "
                           f"+ {settings.scribe_manual_document_minutes:g} min per document; "
                           "set SCRIBE_MANUAL_NOTE_MINUTES / SCRIBE_MANUAL_DOCUMENT_MINUTES to your own baseline."),
        "average_edits_per_note": round(sum(s.edits_count for s in signed) / len(signed), 1) if signed else None,
    }
