"""Hospital and ward entities."""

from sqlalchemy import ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from backend.models.base import Base, TimestampMixin


class Hospital(TimestampMixin, Base):
    """A synthetic or configured hospital site."""

    __tablename__ = "hospitals"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), index=True)
    district: Mapped[str] = mapped_column(String(100), default="Indore")
    state: Mapped[str] = mapped_column(String(100), default="Madhya Pradesh")
    facility_code: Mapped[str | None] = mapped_column(String(80), unique=True)


class Ward(TimestampMixin, Base):
    """A hospital ward or operational unit."""

    __tablename__ = "wards"

    id: Mapped[int] = mapped_column(primary_key=True)
    hospital_id: Mapped[int] = mapped_column(ForeignKey("hospitals.id"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    ward_type: Mapped[str] = mapped_column(String(60))
    floor: Mapped[str | None] = mapped_column(String(40))
    is_active: Mapped[bool] = mapped_column(default=True, nullable=False)
