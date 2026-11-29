"""Auto-reports: generate, review, mock-submit, export, incidents."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.models import User
from backend.services import report_export
from backend.services import reports as svc
from backend.services.auth import require_roles
from backend.services.database import get_db
from backend.services.hospital_state import NotFound, resolve_hospital
from backend.services.transcription import MAX_AUDIO_BYTES, Transcriber, TranscriptionUnavailable

router = APIRouter(prefix="/reports", tags=["reports"])
Viewer = Annotated[User, Depends(require_roles("medical_superintendent", "admin", "cmho", "bed_manager"))]
Approver = Annotated[User, Depends(require_roles("medical_superintendent", "admin"))]
Staff = Annotated[User, Depends(require_roles("nurse", "doctor", "bed_manager", "medical_superintendent", "admin"))]
DB = Annotated[Session, Depends(get_db)]


def _ctx(db, hospital_id):
    try:
        return resolve_hospital(db, hospital_id)
    except NotFound as exc:
        raise HTTPException(404, str(exc)) from exc


def _run(fn, *args):
    try:
        return fn(*args)
    except svc.ReportError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


@router.get("")
def list_reports(_: Viewer, db: DB, hospital_id: int | None = None) -> list[dict]:
    return [{k: v for k, v in svc.serialize(db, r, rv).items() if k != "content"} | {"day": r.content.get("day")}
            for r, rv in svc.recent(db, _ctx(db, hospital_id).hospital.id)]


@router.post("/generate")
async def generate_now(user: Viewer, db: DB, hospital_id: int | None = None) -> dict:
    """'Generate now': today's report on the hospital clock (also produced nightly)."""
    r, rv = await svc.generate(db, _ctx(db, hospital_id), user)
    return svc.serialize(db, r, rv)


@router.get("/{report_id}")
def get_report(report_id: int, _: Viewer, db: DB) -> dict:
    return svc.serialize(db, *_run(svc._load, db, report_id))


class ReviewBody(BaseModel):
    note: str | None = Field(default=None, max_length=1000)


@router.post("/{report_id}/review")
def review(report_id: int, body: ReviewBody, user: Approver, db: DB) -> dict:
    return svc.serialize(db, *_run(svc.mark_reviewed, db, report_id, user, body.note))


class SubmitBody(BaseModel):
    ack_number: str | None = Field(default=None, max_length=80)


@router.post("/{report_id}/submit")
def submit(report_id: int, user: Approver, db: DB, body: SubmitBody | None = None) -> dict:
    """Record the IHIP submission: with IHIP_MODE=manual, send the portal's acknowledgement number."""
    return svc.serialize(db, *_run(svc.submit, db, report_id, user, body.ack_number if body else None))


@router.get("/{report_id}/ihip.csv")
def ihip_sheet(report_id: int, _: Viewer, db: DB) -> Response:
    """Surveillance figures laid out for the IHIP portal (check the state's current template before uploading)."""
    from backend.services.integrations import ihip_sheet as sheet

    r, _rv = _run(svc._load, db, report_id)
    body = sheet(r.content, r.content.get("hospital", ""))
    return Response(body, media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="ihip-{r.content.get("day")}.csv"'})


@router.get("/{report_id}/pdf")
def pdf(report_id: int, _: Viewer, db: DB) -> Response:
    data = svc.serialize(db, *_run(svc._load, db, report_id))
    return Response(report_export.to_pdf(data), media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="report-{data["content"]["day"]}-{report_id}.pdf"'})


@router.get("/{report_id}/xlsx")
def xlsx(report_id: int, _: Viewer, db: DB) -> Response:
    data = svc.serialize(db, *_run(svc._load, db, report_id))
    return Response(report_export.to_xlsx(data),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="report-{data["content"]["day"]}-{report_id}.xlsx"'})


class IncidentText(BaseModel):
    text: str = Field(min_length=5, max_length=5000)


@router.post("/incidents")
async def file_incident(body: IncidentText, user: Staff, db: DB, hospital_id: int | None = None) -> dict:
    try:
        inc = await svc.file_incident(db, _ctx(db, hospital_id), user, body.text, "typed")
    except svc.ReportError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    return svc.incident_json(inc)


@router.post("/incidents/voice")
async def file_incident_voice(user: Staff, db: DB, audio: UploadFile = File(...), hospital_id: int | None = None) -> dict:
    """Voice note -> Whisper -> structured incident. Audio is not stored."""
    data = await audio.read(MAX_AUDIO_BYTES + 1)
    try:
        t = await Transcriber().transcribe(data, audio.filename or "incident.webm", audio.content_type)
    except TranscriptionUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    inc = await svc.file_incident(db, _ctx(db, hospital_id), user, t.text, t.source)
    return svc.incident_json(inc)
