"""Patient chat channels behind one interface: web chat and Twilio WhatsApp.

Every outgoing message is stored in ``opd_chat_messages`` (the web chat polls
them). For WhatsApp chats the message is also sent through Twilio's REST API;
quick-reply options are rendered as a numbered list because plain WhatsApp
sandbox messages have no buttons.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from xml.sax.saxutils import escape

import httpx
from sqlalchemy.orm import Session

from backend.models import OpdChat, OpdChatMessage
from backend.services.config import get_settings

log = logging.getLogger(__name__)


@dataclass
class Outgoing:
    text: str
    options: list[dict[str, str]] | None = None
    kind: str = "text"
    payload: dict[str, Any] | None = field(default=None)


def as_plain_text(msg: Outgoing) -> str:
    """WhatsApp rendering: options become a numbered list."""
    if not msg.options:
        return msg.text
    lines = [msg.text, ""] + [f"{o['value']}. {o['label']}" if o["value"].isdigit() else f"• {o['label']}"
                              for o in msg.options]
    return "\n".join(lines)


def record_incoming(db: Session, chat: OpdChat, text: str) -> OpdChatMessage:
    m = OpdChatMessage(chat_id=chat.id, direction="in", text=text, kind="text")
    db.add(m)
    chat.last_message_at = datetime.now(UTC)
    return m


async def deliver(db: Session, chat: OpdChat, messages: list[Outgoing]) -> list[OpdChatMessage]:
    rows = []
    for msg in messages:
        row = OpdChatMessage(chat_id=chat.id, direction="out", text=msg.text, kind=msg.kind,
                             options=msg.options, payload=msg.payload)
        db.add(row)
        rows.append(row)
    chat.last_message_at = datetime.now(UTC)
    db.flush()
    if chat.channel == "whatsapp" and twilio_configured():
        for msg in messages:
            await send_whatsapp(chat.chat_key, as_plain_text(msg))
    return rows


# ------------------------------------------------------------------- Twilio
def twilio_configured() -> bool:
    s = get_settings()
    return bool(s.twilio_account_sid and s.twilio_auth_token.get_secret_value() and s.twilio_whatsapp_from)


async def send_whatsapp(to: str, body: str) -> None:
    s = get_settings()
    url = f"https://api.twilio.com/2010-04-01/Accounts/{s.twilio_account_sid}/Messages.json"
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.post(url, auth=(s.twilio_account_sid, s.twilio_auth_token.get_secret_value()),
                                  data={"From": s.twilio_whatsapp_from, "To": to, "Body": body[:1600]})
            r.raise_for_status()
    except httpx.HTTPError as exc:
        log.warning("WhatsApp send failed: %s", exc)


def twilio_signature(url: str, params: dict[str, str], auth_token: str) -> str:
    """Twilio request signature: HMAC-SHA1 over the URL plus sorted POST params."""
    payload = url + "".join(f"{k}{params[k]}" for k in sorted(params))
    digest = hmac.new(auth_token.encode(), payload.encode(), hashlib.sha1).digest()
    return base64.b64encode(digest).decode()


def valid_twilio_request(url: str, params: dict[str, str], signature: str | None) -> bool:
    token = get_settings().twilio_auth_token.get_secret_value()
    if not token or not signature:
        return False
    return hmac.compare_digest(twilio_signature(url, params, token), signature)


def twiml(messages: list[Outgoing]) -> str:
    body = "".join(f"<Message>{escape(as_plain_text(m)[:1600])}</Message>" for m in messages)
    return f'<?xml version="1.0" encoding="UTF-8"?><Response>{body}</Response>'
