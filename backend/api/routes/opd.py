"""Smart OPD: public patient chat, WhatsApp webhook, front desk, TV display."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models import OpdChat, User
from backend.services import opd as svc
from backend.services import opd_chat
from backend.services.auth import require_roles
from backend.services.channels import twilio_configured, twiml, valid_twilio_request
from backend.services.config import get_settings
from backend.services.database import get_db
from backend.services.hospital_state import NotFound, resolve_hospital

router = APIRouter(prefix="/opd", tags=["opd"])
FRONT_DESK = ("nurse", "medical_superintendent", "admin", "bed_manager")
Staff = Annotated[User, Depends(require_roles(*FRONT_DESK, "doctor"))]
FrontDesk = Annotated[User, Depends(require_roles(*FRONT_DESK))]
DB = Annotated[Session, Depends(get_db)]


def _ctx(db: Session, hospital_id: int | None):
    try:
        return resolve_hospital(db, hospital_id)
    except NotFound as exc:
        raise HTTPException(404, str(exc)) from exc


async def _guard(coro):
    try:
        return await coro
    except svc.OpdError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


def _chat(db: Session, key: str) -> OpdChat:
    chat = db.scalar(select(OpdChat).where(OpdChat.chat_key == key, OpdChat.channel == "web"))
    if chat is None:
        raise HTTPException(404, "Chat not found")
    return chat


# ------------------------------------------------- public patient web chat
class NewChat(BaseModel):
    hospital_id: int | None = None


@router.post("/chat")
async def new_chat(body: NewChat, db: DB) -> dict:
    """Start a web chat. The returned ``chat_key`` is the only credential: keep it private."""
    chat, rows = await opd_chat.start_web_chat(db, _ctx(db, body.hospital_id))
    return {"chat_key": chat.chat_key, "hospital": chat_ctx_name(db, chat),
            "messages": [opd_chat.message_json(m) for m in rows]}


def chat_ctx_name(db: Session, chat: OpdChat) -> str:
    return opd_chat.chat_ctx(db, chat).hospital.name.split(" [")[0]


class ChatText(BaseModel):
    text: str = Field(min_length=1, max_length=500)


@router.post("/chat/{chat_key}/messages")
async def send_message(chat_key: str, body: ChatText, db: DB) -> dict:
    chat = _chat(db, chat_key)
    rows = await opd_chat.post_message(db, chat, body.text)
    return {"messages": [opd_chat.message_json(m) for m in rows], "state": chat.state}


@router.get("/chat/{chat_key}/messages")
def get_messages(chat_key: str, db: DB, after: int = 0) -> dict:
    chat = _chat(db, chat_key)
    return {"hospital": chat_ctx_name(db, chat), "state": chat.state, "language": chat.language,
            "messages": [opd_chat.message_json(m) for m in opd_chat.messages_after(db, chat, after)]}


# ------------------------------------------------------- Twilio WhatsApp
@router.post("/whatsapp/webhook")
async def whatsapp_webhook(request: Request, db: DB) -> Response:
    """Twilio WhatsApp sandbox webhook (configure it as POST <PUBLIC_BASE_URL>/api/v1/opd/whatsapp/webhook)."""
    if not twilio_configured():
        raise HTTPException(503, "WhatsApp is not configured (set TWILIO_* in .env)")
    form = {k: str(v) for k, v in (await request.form()).items()}
    base = get_settings().public_base_url.rstrip("/")
    url = f"{base}{request.url.path}" if base else str(request.url)
    if not valid_twilio_request(url, form, request.headers.get("X-Twilio-Signature")):
        raise HTTPException(403, "Invalid Twilio signature")
    sender, text = form.get("From", ""), form.get("Body", "")
    if not sender.startswith("whatsapp:"):
        raise HTTPException(422, "Not a WhatsApp message")
    replies = await opd_chat.whatsapp_inbound(db, _ctx(db, None), sender, text)
    return Response(twiml(replies), media_type="application/xml")


# ------------------------------------------------------------- public TV
@router.get("/display")
def tv_display(db: DB, hospital_id: int | None = None) -> dict:
    """'Now serving' board. Token numbers only, no patient details."""
    return svc.display(db, _ctx(db, hospital_id))


# ------------------------------------------------------------ front desk
@router.get("/front-desk")
def front_desk(_: FrontDesk, db: DB, hospital_id: int | None = None) -> dict:
    return svc.front_desk(db, _ctx(db, hospital_id))


@router.get("/queue/{code}")
def department_queue(code: str, _: Staff, db: DB, hospital_id: int | None = None) -> dict:
    """Waiting tokens with registration details (doctor's OPD panel)."""
    try:
        return svc.department_queue(db, _ctx(db, hospital_id), code.upper())
    except svc.OpdError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


@router.post("/departments/{code}/call-next")
async def call_next(code: str, user: Staff, db: DB, hospital_id: int | None = None) -> dict:
    return await _guard(svc.call_next(db, _ctx(db, hospital_id), code.upper(), user))


@router.post("/tokens/{token_id}/call")
async def call_token(token_id: int, user: Staff, db: DB, hospital_id: int | None = None) -> dict:
    ctx = _ctx(db, hospital_id)
    return await _guard(_with_token(db, ctx, token_id, lambda t: svc.call_token(db, ctx, t, user)))


class StatusBody(BaseModel):
    status: Literal["completed", "not_seen", "waiting"]


@router.post("/tokens/{token_id}/status")
async def token_status(token_id: int, body: StatusBody, user: FrontDesk, db: DB,
                       hospital_id: int | None = None) -> dict:
    ctx = _ctx(db, hospital_id)
    return await _guard(_with_token(db, ctx, token_id, lambda t: svc.set_status(db, ctx, t, body.status, user)))


class DepartmentBody(BaseModel):
    department: str = Field(min_length=2, max_length=10)


@router.post("/tokens/{token_id}/department")
async def override_department(token_id: int, body: DepartmentBody, user: FrontDesk, db: DB,
                              hospital_id: int | None = None) -> dict:
    """Front-desk override of the suggested department."""
    ctx = _ctx(db, hospital_id)
    return await _guard(_with_token(db, ctx, token_id,
                                    lambda t: svc.override_department(db, ctx, t, body.department.upper(), user)))


async def _with_token(db, ctx, token_id, fn):
    return await fn(svc.get_token(db, token_id, ctx))
