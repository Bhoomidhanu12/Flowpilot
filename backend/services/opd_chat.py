"""Patient chat sessions (web and WhatsApp) and the background queue notifier."""

from __future__ import annotations

import asyncio
import logging
import secrets
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.agents.registration_agent import RegistrationAgent
from backend.models import Hospital, OpdChat, OpdChatMessage
from backend.services import opd as opd_service
from backend.services.channels import Outgoing, deliver, record_incoming
from backend.services.hospital_state import HospitalContext, context_for

log = logging.getLogger(__name__)
MAX_TEXT = 500


def message_json(m: OpdChatMessage) -> dict:
    return {"id": m.id, "direction": m.direction, "text": m.text, "kind": m.kind, "options": m.options,
            "payload": m.payload, "at": m.created_at.replace(tzinfo=UTC).isoformat()
            if m.created_at.tzinfo is None else m.created_at.isoformat()}


def chat_ctx(db: Session, chat: OpdChat) -> HospitalContext:
    return context_for(db, db.get(Hospital, chat.hospital_id))


async def start_web_chat(db: Session, ctx: HospitalContext) -> tuple[OpdChat, list[OpdChatMessage]]:
    chat = OpdChat(channel="web", chat_key=secrets.token_urlsafe(24), hospital_id=ctx.hospital.id,
                   state="start", data={})
    db.add(chat)
    db.flush()
    out = await RegistrationAgent(db, ctx, chat).handle("")
    rows = await deliver(db, chat, out)
    db.commit()
    return chat, rows


async def post_message(db: Session, chat: OpdChat, text: str) -> list[OpdChatMessage]:
    text = (text or "").strip()[:MAX_TEXT]
    ctx = chat_ctx(db, chat)
    record_incoming(db, chat, text)
    out = await RegistrationAgent(db, ctx, chat).handle(text)
    rows = await deliver(db, chat, out)
    db.commit()
    return rows


def messages_after(db: Session, chat: OpdChat, after_id: int = 0) -> list[OpdChatMessage]:
    return list(db.scalars(select(OpdChatMessage).where(OpdChatMessage.chat_id == chat.id,
                                                          OpdChatMessage.id > after_id)
                           .order_by(OpdChatMessage.id).limit(200)))


async def whatsapp_inbound(db: Session, ctx: HospitalContext, sender: str, text: str) -> list[Outgoing]:
    """Handle one Twilio WhatsApp message; returns the replies (sent back as TwiML)."""
    chat = db.scalar(select(OpdChat).where(OpdChat.chat_key == sender))
    if chat is None:
        chat = OpdChat(channel="whatsapp", chat_key=sender, hospital_id=ctx.hospital.id, state="start", data={})
        db.add(chat)
        db.flush()
    record_incoming(db, chat, text[:MAX_TEXT])
    out = await RegistrationAgent(db, chat_ctx(db, chat), chat).handle(text[:MAX_TEXT])
    # Store the replies; they go back in the webhook response, not through the REST API.
    for msg in out:
        db.add(OpdChatMessage(chat_id=chat.id, direction="out", text=msg.text, kind=msg.kind,
                              options=msg.options, payload=msg.payload))
    db.commit()
    return out


async def notify_once(session_factory: Callable[[], Session]) -> int:
    """Send pending queue milestones for every hospital with recent chats."""
    sent = 0
    with session_factory() as db:
        since = datetime.now(UTC) - timedelta(hours=14)
        hospital_ids = set(db.scalars(select(OpdChat.hospital_id).where(
            OpdChat.registration_id.is_not(None), OpdChat.last_message_at >= since)))
        for hid in hospital_ids:
            ctx = context_for(db, db.get(Hospital, hid))
            sent += await opd_service.notify_all(db, ctx)
        db.commit()
    return sent


async def notifier_loop(session_factory: Callable[[], Session], interval: float = 20.0) -> None:
    while True:
        try:
            await notify_once(session_factory)
        except Exception:  # keep running across transient errors
            log.exception("OPD queue notifier failed")
        await asyncio.sleep(interval)
