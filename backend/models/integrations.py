"""External integrations: district facility register and capacity reports, API keys (spec 14)."""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from backend.models.base import Base, TimestampMixin, utc_now


class Facility(TimestampMixin, Base):
    """A health facility in the district (from the CMHO's register / ABDM Health Facility Registry)."""

    __tablename__ = "facilities"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(160))
    kind: Mapped[str] = mapped_column(String(80), default="Health facility")
    block: Mapped[str | None] = mapped_column(String(80), nullable=True)
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    hfr_id: Mapped[str | None] = mapped_column(String(40), nullable=True)  # ABDM Health Facility Registry ID
    beds_total: Mapped[int] = mapped_column(Integer, default=0)
    icu_total: Mapped[int] = mapped_column(Integer, default=0)
    ed_capacity: Mapped[int] = mapped_column(Integer, default=0)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    update_token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)


class FacilityStatus(Base):
    """One capacity / case-count report from a facility."""

    __tablename__ = "facility_status"

    id: Mapped[int] = mapped_column(primary_key=True)
    facility_id: Mapped[int] = mapped_column(ForeignKey("facilities.id"), index=True)
    reported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, index=True)
    beds_free: Mapped[int] = mapped_column(Integer)
    icu_free: Mapped[int] = mapped_column(Integer, default=0)
    ed_waiting: Mapped[int] = mapped_column(Integer, default=0)
    fever_cases: Mapped[int | None] = mapped_column(Integer, nullable=True)
    dengue_cases: Mapped[int | None] = mapped_column(Integer, nullable=True)
    diarrhoea_cases: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source: Mapped[str] = mapped_column(String(20))  # link | api | csv | admin
    reported_by: Mapped[str | None] = mapped_column(String(120), nullable=True)


class ApiKey(TimestampMixin, Base):
    """A key for an outside system (108 operator, facility feed). Only the SHA-256 hash is stored."""

    __tablename__ = "api_keys"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    purpose: Mapped[str] = mapped_column(String(30), index=True)  # 108 | facility_feed
    prefix: Mapped[str] = mapped_column(String(12))
    key_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
