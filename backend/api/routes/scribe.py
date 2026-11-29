"""AI scribe API for doctors."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.models import User
from backend.services import scribe as svc
from backend.services.auth import require_roles
from backend.services.config import get_settings
from backend.services.database import get_db
from backend.services.hospital_state import NotFound, resolve_hospital
from backend.services.transcription import MAX_AUDIO_BYTES, Transcriber

router = APIRouter(prefix="/scribe", tags=["scribe"])
Doctor = Annotated[User, Depends(require_roles("doctor"))]
StatsViewer = Annotated[User, Depends(require_roles("doctor", "medical_superintendent", "admin"))]
DB = Annotated[Session, Depends(get_db)]
DocumentKind = Literal["prescription", "referral_letter", "medical_certificate", "discharge_summary"]


def _guard(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except svc.ScribeError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


async def _guard_async(coro):
    try:
        return await coro
    except svc.ScribeError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


@router.get("/config")
def config(_: Doctor) -> dict[str, Any]:
    """Consent text, transcription/LLM availability, and demo samples."""
    s = get_settings()
    return {"consent_text": svc.CONSENT_TEXT, "transcription": Transcriber().status(),
            "llm": {"mode": s.llm_mode, "provider": s.llm_provider, "model": s.llm_model},
            "samples": svc.samples(), "max_audio_mb": MAX_AUDIO_BYTES // (1024 * 1024)}


@router.get("/samples/{sample_id}/audio")
def sample_audio(sample_id: str, _: Doctor) -> FileResponse:
    path = _guard(svc.sample_audio_path, sample_id)
    if not path.exists():
        raise HTTPException(404, "Sample audio not generated")
    return FileResponse(path, media_type="audio/wav", filename=path.name)


@router.get("/encounters")
def encounters(_: Doctor, db: DB, q: str | None = None, hospital_id: int | None = None) -> list[dict]:
    try:
        ctx = resolve_hospital(db, hospital_id)
    except NotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    return svc.search_encounters(db, ctx.hospital.id, q)


@router.get("/encounters/{encounter_id}")
def encounter(encounter_id: int, _: Doctor, db: DB) -> dict:
    """One encounter with patient and OPD registration details (symptoms, suggested department)."""
    info = svc._encounter_info(db, encounter_id)
    if info is None:
        raise HTTPException(404, "Encounter not found")
    return info


class StartBody(BaseModel):
    consent: bool
    consent_language: Literal["en", "hi"] = "en"
    encounter_id: int | None = None
    language_hint: Literal["auto", "en", "hi", "hinglish"] = "auto"
    sample_id: str | None = None


@router.post("/sessions")
def start_session(body: StartBody, user: Doctor, db: DB) -> dict:
    """Start (the clock starts here). Consent is required."""
    s = _guard(svc.start, db, user, consent=body.consent, language=body.consent_language,
               encounter_id=body.encounter_id, language_hint=body.language_hint, sample_id=body.sample_id)
    return svc.serialize(db, s)


@router.get("/sessions/{session_id}")
def get_session(session_id: int, user: Doctor, db: DB) -> dict:
    return svc.serialize(db, _guard(svc._session, db, session_id, user))


@router.post("/sessions/{session_id}/audio")
async def upload_audio(session_id: int, user: Doctor, db: DB, audio: UploadFile = File(...)) -> dict:
    """Transcribe with Whisper. The audio is not stored."""
    s = _guard(svc._session, db, session_id, user)
    data = await audio.read(MAX_AUDIO_BYTES + 1)
    s = await _guard_async(svc.transcribe_audio(db, s, data, audio.filename or "audio.webm", audio.content_type))
    return svc.serialize(db, s)


class TranscriptBody(BaseModel):
    text: str = Field(default="", max_length=20000)
    source: Literal["typed", "sample_reference"] = "typed"


@router.post("/sessions/{session_id}/transcript")
def set_transcript(session_id: int, body: TranscriptBody, user: Doctor, db: DB) -> dict:
    """Use a typed/pasted transcript, or a sample's reference transcript."""
    s = _guard(svc._session, db, session_id, user)
    text = body.text or ("-" if body.source == "sample_reference" else "")
    return svc.serialize(db, _guard(svc.set_transcript, db, s, text, body.source))


@router.post("/sessions/{session_id}/note")
async def draft_note(session_id: int, user: Doctor, db: DB) -> dict:
    """Structure the transcript into a note (LLM with evidence checks, or rules)."""
    s = _guard(svc._session, db, session_id, user)
    return svc.serialize(db, await _guard_async(svc.draft_note(db, s)))


class DraftBody(BaseModel):
    note: dict[str, Any] | None = None
    documents: dict[str, str | None] | None = None
    encounter_id: int | None = None


@router.put("/sessions/{session_id}/draft")
def save_draft(session_id: int, body: DraftBody, user: Doctor, db: DB) -> dict:
    s = _guard(svc._session, db, session_id, user)
    return svc.serialize(db, _guard(svc.save_draft, db, s, note=body.note, documents=body.documents,
                                    encounter_id=body.encounter_id))


class DocumentBody(BaseModel):
    registration_no: str | None = Field(default=None, max_length=40)


@router.post("/sessions/{session_id}/documents/{kind}")
def draft_document(session_id: int, kind: DocumentKind, body: DocumentBody, user: Doctor, db: DB) -> dict:
    """One-click draft of a prescription, referral, certificate or discharge summary."""
    s = _guard(svc._session, db, session_id, user)
    return svc.serialize(db, _guard(svc.draft_document, db, s, kind, user, body.registration_no))


class SignBody(BaseModel):
    note: dict[str, Any]
    documents: dict[str, str] = Field(default_factory=dict)
    encounter_id: int | None = None


@router.post("/sessions/{session_id}/sign")
async def sign(session_id: int, body: SignBody, user: Doctor, db: DB) -> dict:
    """The doctor signs: the note and documents become signed clinical notes."""
    s = _guard(svc._session, db, session_id, user)
    s = await _guard_async(svc.sign(db, s, user, note=body.note, documents=body.documents,
                                    encounter_id=body.encounter_id))
    return svc.serialize(db, s)


@router.post("/sessions/{session_id}/discard")
def discard(session_id: int, user: Doctor, db: DB) -> dict:
    s = _guard(svc._session, db, session_id, user)
    return svc.serialize(db, _guard(svc.discard, db, s, user))


@router.get("/stats")
def stats(user: StatsViewer, db: DB) -> dict:
    """Signed notes, Start-to-Sign times, and estimated time saved."""
    return svc.stats(db, user)
