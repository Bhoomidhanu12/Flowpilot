"""Smart OPD: patient chat conversations and self-registrations."""

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, CheckConstraint, DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.models.base import Base, TimestampMixin


class OpdChat(TimestampMixin, Base):
    """One patient conversation on a channel (web chat or WhatsApp)."""

    __tablename__ = "opd_chats"
    __table_args__ = (
        CheckConstraint("channel IN ('web', 'whatsapp')", name="ck_opd_chat_channel"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    channel: Mapped[str] = mapped_column(String(20))
    # web: unguessable random key held by the browser; whatsapp: "whatsapp:+91..."
    chat_key: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    hospital_id: Mapped[int] = mapped_column(ForeignKey("hospitals.id"), index=True)
    language: Mapped[str | None] = mapped_column(String(5), nullable=True)
    state: Mapped[str] = mapped_column(String(30), default="start")
    data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    registration_id: Mapped[int | None] = mapped_column(ForeignKey("opd_registrations.id"), nullable=True)
    last_message_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class OpdChatMessage(TimestampMixin, Base):
    __tablename__ = "opd_chat_messages"
    __table_args__ = (
        CheckConstraint("direction IN ('in', 'out')", name="ck_opd_msg_direction"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    chat_id: Mapped[int] = mapped_column(ForeignKey("opd_chats.id"), index=True)
    direction: Mapped[str] = mapped_column(String(5))
    text: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(String(20), default="text")  # text | token | queue | emergency
    options: Mapped[list[dict[str, str]] | None] = mapped_column(JSON, nullable=True)
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)


class OpdRegistration(TimestampMixin, Base):
    """What the patient told the registration agent, and the token it led to."""

    __tablename__ = "opd_registrations"
    __table_args__ = (
        CheckConstraint("status IN ('registered', 'emergency_redirect')", name="ck_opd_reg_status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    hospital_id: Mapped[int] = mapped_column(ForeignKey("hospitals.id"), index=True)
    chat_id: Mapped[int | None] = mapped_column(ForeignKey("opd_chats.id"), nullable=True)
    patient_id: Mapped[int | None] = mapped_column(ForeignKey("patients.id"), nullable=True, index=True)
    encounter_id: Mapped[int | None] = mapped_column(ForeignKey("encounters.id"), nullable=True, index=True)
    token_id: Mapped[int | None] = mapped_column(ForeignKey("opd_tokens.id"), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(30), default="registered")
    language: Mapped[str] = mapped_column(String(5), default="en")
    symptoms: Mapped[str] = mapped_column(Text)
    suggested_department: Mapped[str | None] = mapped_column(String(20), nullable=True)
    suggestion_reasons: Mapped[list[str]] = mapped_column(JSON, default=list)
    department: Mapped[str | None] = mapped_column(String(20), nullable=True)  # final code
    department_set_by: Mapped[str] = mapped_column(String(30), default="patient")  # patient | front_desk
    overridden_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    red_flags: Mapped[list[str]] = mapped_column(JSON, default=list)
    abha_status: Mapped[str] = mapped_column(String(20), default="not_given")  # not_given|verified|not_found
    channel: Mapped[str] = mapped_column(String(20), default="web")
    registered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
