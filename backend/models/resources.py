"""Beds and operational resource entities."""

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from backend.models.base import Base, TimestampMixin


class Bed(TimestampMixin, Base):
    """A bed with an explicit operational state."""

    __tablename__ = "beds"
    __table_args__ = (
        CheckConstraint(
            "status IN ('free', 'occupied', 'cleaning', 'reserved', 'blocked', 'freeing')",
            name="ck_beds_status",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    ward_id: Mapped[int] = mapped_column(ForeignKey("wards.id"), index=True)
    bed_number: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(20), default="free", index=True)
    current_patient_id: Mapped[int | None] = mapped_column(
        ForeignKey("patients.id"), nullable=True
    )
    expected_free_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
