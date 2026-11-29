"""AI scribe sessions: consent, transcript, AI draft, doctor-signed note."""

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, CheckConstraint, DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.models.base import Base, TimestampMixin


class ScribeSession(TimestampMixin, Base):
    """One recorded consultation, from consent to the doctor's signature.

    Audio is never stored: it is transcribed and discarded. Everything the AI
    produces stays a draft (``status`` != 'signed') until the doctor signs.
    """

    __tablename__ = "scribe_sessions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('started', 'transcribed', 'drafted', 'signed', 'discarded')",
            name="ck_scribe_status",
        ),
        CheckConstraint("consent_given = 1", name="ck_scribe_consent"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    doctor_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    encounter_id: Mapped[int | None] = mapped_column(ForeignKey("encounters.id"), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(20), default="started", index=True)
    consent_given: Mapped[bool] = mapped_column(nullable=False)
    consent_text: Mapped[str] = mapped_column(Text)
    consent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    language_hint: Mapped[str] = mapped_column(String(20), default="auto")
    sample_id: Mapped[str | None] = mapped_column(String(60), nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    audio_seconds: Mapped[float | None] = mapped_column(nullable=True)
    transcript: Mapped[str | None] = mapped_column(Text, nullable=True)
    transcript_source: Mapped[str | None] = mapped_column(String(40), nullable=True)
    detected_language: Mapped[str | None] = mapped_column(String(20), nullable=True)
    ai_note: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)  # as drafted
    note: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)  # current (edited)
    note_source: Mapped[str | None] = mapped_column(String(30), nullable=True)
    warnings: Mapped[list[str]] = mapped_column(JSON, default=list)
    documents: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    signed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    signed_note_id: Mapped[int | None] = mapped_column(ForeignKey("clinical_notes.id"), nullable=True)
    start_to_sign_seconds: Mapped[float | None] = mapped_column(nullable=True)
    edits_count: Mapped[int] = mapped_column(default=0)
