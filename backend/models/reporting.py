"""Report review workflow and staff incident reports."""

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, CheckConstraint, DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.models.base import Base, TimestampMixin


class ReportReview(TimestampMixin, Base):
    """Status of a generated ``Report``: draft -> reviewed -> submitted (mock)."""

    __tablename__ = "report_reviews"
    __table_args__ = (
        CheckConstraint("status IN ('draft', 'reviewed', 'submitted')", name="ck_report_review_status"),
    )

    report_id: Mapped[int] = mapped_column(ForeignKey("reports.id"), primary_key=True)
    status: Mapped[str] = mapped_column(String(20), default="draft", index=True)
    trigger: Mapped[str] = mapped_column(String(20), default="manual")  # manual | nightly
    reviewed_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    submitted_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    submission_ref: Mapped[str | None] = mapped_column(String(60), nullable=True)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)


class Incident(TimestampMixin, Base):
    """A safety incident filed by staff (voice note or text), structured by the incident agent."""

    __tablename__ = "incidents"
    __table_args__ = (
        CheckConstraint("status IN ('open', 'reviewed', 'closed')", name="ck_incident_status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    hospital_id: Mapped[int] = mapped_column(ForeignKey("hospitals.id"), index=True)
    reported_by_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    reported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    transcript: Mapped[str] = mapped_column(Text)
    transcript_source: Mapped[str] = mapped_column(String(30))  # whisper_groq | faster_whisper | typed
    structured: Mapped[dict[str, Any]] = mapped_column(JSON)
    structuring_source: Mapped[str] = mapped_column(String(20))  # llm | llm_recording | rules
    category: Mapped[str] = mapped_column(String(40), index=True)
    severity: Mapped[str] = mapped_column(String(20), index=True)
    status: Mapped[str] = mapped_column(String(20), default="open")


class Evaluation(TimestampMixin, Base):
    """A baseline-vs-FlowPilot simulation comparison (same seed), shown on /impact."""

    __tablename__ = "evaluations"

    id: Mapped[int] = mapped_column(primary_key=True)
    days: Mapped[float]
    seed: Mapped[int]
    dengue_surge: Mapped[bool] = mapped_column(default=False)
    results: Mapped[dict[str, Any]] = mapped_column(JSON)
