"""External integrations (docs/specs/14-integrations.md).

* District facility register + capacity reports (update link, API, CSV)
* API keys for outside systems (108 operator, facility feeds): random, shown once, SHA-256 at rest
* IHIP upload sheet
* ABDM (ABHA) sandbox connection check
"""

from __future__ import annotations

import csv
import hashlib
import io
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.agents.bed_agent import IST, as_utc
from backend.harness.approval import ApprovalDenied, authorize
from backend.models import ApiKey, Facility, FacilityStatus, User
from backend.services.audit import record_audit
from backend.services.config import get_settings

CSV_COLUMNS = ["code", "name", "kind", "block", "lat", "lon", "hfr_id", "beds_total", "icu_total", "ed_capacity"]
CSV_TEMPLATE = ",".join(CSV_COLUMNS) + "\nMHOW-CHC,Mhow Community Health Centre,Community health centre,Mhow,22.5524,75.7570,,60,4,8\n"
KEY_PURPOSES = {"108": "108 ambulance operator", "facility_feed": "Facility capacity feed"}
# District bounds (Indore and neighbours): rejects swapped or mistyped coordinates
LAT_RANGE, LON_RANGE = (21.5, 24.0), (74.5, 77.5)


class IntegrationError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def now() -> datetime:
    return datetime.now(UTC)


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def _authorize(action: str, user: User) -> None:
    try:
        authorize(action, user)
    except ApprovalDenied as exc:
        raise IntegrationError(403, str(exc)) from exc


# --------------------------------------------------------------- facilities
def _int(v: Any, field: str, lo: int = 0, hi: int = 100000) -> int:
    try:
        n = int(float(str(v).strip()))
    except (TypeError, ValueError):
        raise IntegrationError(422, f"{field}: enter a whole number") from None
    if not lo <= n <= hi:
        raise IntegrationError(422, f"{field}: must be between {lo} and {hi}")
    return n


def _coord(v: Any, field: str, rng: tuple[float, float]) -> float:
    try:
        x = float(str(v).strip())
    except (TypeError, ValueError):
        raise IntegrationError(422, f"{field}: enter a decimal number") from None
    if not rng[0] <= x <= rng[1]:
        raise IntegrationError(422, f"{field} {x} is outside the district (check latitude and longitude are not swapped)")
    return x


def upsert_facility(db: Session, user: User, row: dict[str, Any]) -> tuple[Facility, bool]:
    _authorize("facility.manage", user)
    code = str(row.get("code") or "").strip().upper()
    name = str(row.get("name") or "").strip()
    if not code or not name:
        raise IntegrationError(422, "Each facility needs a code and a name")
    f = db.scalar(select(Facility).where(Facility.code == code))
    created = f is None
    if f is None:
        f = Facility(code=code, name=name, lat=0, lon=0)
        db.add(f)
    f.name = name
    f.kind = str(row.get("kind") or "Health facility").strip()[:80]
    f.block = (str(row.get("block") or "").strip() or None)
    f.lat = _coord(row.get("lat"), "lat", LAT_RANGE)
    f.lon = _coord(row.get("lon"), "lon", LON_RANGE)
    f.hfr_id = (str(row.get("hfr_id") or "").strip() or None)
    f.beds_total = _int(row.get("beds_total") or 0, "beds_total")
    f.icu_total = _int(row.get("icu_total") or 0, "icu_total")
    f.ed_capacity = _int(row.get("ed_capacity") or 0, "ed_capacity")
    f.active = str(row.get("active", "true")).strip().lower() not in ("false", "0", "no")
    db.flush()
    return f, created


def import_csv(db: Session, user: User, text: str) -> dict[str, Any]:
    _authorize("facility.manage", user)
    reader = csv.DictReader(io.StringIO(text.strip()))
    missing = [c for c in ("code", "name", "lat", "lon") if c not in (reader.fieldnames or [])]
    if missing:
        raise IntegrationError(422, f"Missing columns: {', '.join(missing)}. Use the template.")
    created = updated = 0
    errors: list[str] = []
    for i, row in enumerate(reader, start=2):
        try:
            with db.begin_nested():
                _, new = upsert_facility(db, user, row)
            created += new
            updated += not new
        except IntegrationError as exc:
            errors.append(f"line {i}: {exc}")
    record_audit(db, actor_type="human", actor_user_id=user.id, action="facility.imported", entity_type="facility",
                 entity_id=None, details={"created": created, "updated": updated, "errors": len(errors)})
    db.commit()
    return {"created": created, "updated": updated, "errors": errors[:20]}


def issue_update_link(db: Session, user: User, facility_id: int) -> str:
    """A new secret token for the facility's update link (the old link stops working). Shown once."""
    _authorize("facility.manage", user)
    f = db.get(Facility, facility_id)
    if f is None:
        raise IntegrationError(404, "Facility not found")
    token = secrets.token_urlsafe(24)
    f.update_token_hash = _hash(token)
    record_audit(db, actor_type="human", actor_user_id=user.id, action="facility.update_link_issued",
                 entity_type="facility", entity_id=f.id, details={"code": f.code})
    db.commit()
    return token


def facility_by_token(db: Session, token: str) -> Facility:
    f = db.scalar(select(Facility).where(Facility.update_token_hash == _hash(token), Facility.active.is_(True)))
    if f is None:
        raise IntegrationError(404, "This update link is not valid. Ask the CMHO office for a new one.")
    return f


def record_status(db: Session, f: Facility, data: dict[str, Any], source: str, reported_by: str | None) -> FacilityStatus:
    # Totals the register does not know yet (0 = unknown) are set by the facility itself in its report.
    for field in ("beds_total", "icu_total"):
        if data.get(field) not in (None, ""):
            total = _int(data[field], field, 0, 100000)
            if total != getattr(f, field):
                record_audit(db, actor_type="human", action="facility.totals_reported", entity_type="facility",
                             entity_id=f.id, details={field: total, "previous": getattr(f, field), "by": reported_by})
                setattr(f, field, total)
    beds_free = _int(data.get("beds_free"), "beds_free", 0, f.beds_total or 100000)
    icu_free = _int(data.get("icu_free") or 0, "icu_free", 0, f.icu_total or 100000)
    ed_waiting = _int(data.get("ed_waiting") or 0, "ed_waiting", 0, 10000)
    cases = {k: (_int(data[k], k, 0, 10000) if data.get(k) not in (None, "") else None)
             for k in ("fever_cases", "dengue_cases", "diarrhoea_cases")}
    st = FacilityStatus(facility_id=f.id, reported_at=now(), beds_free=beds_free, icu_free=icu_free,
                        ed_waiting=ed_waiting, source=source, reported_by=(reported_by or "")[:120] or None, **cases)
    db.add(st)
    record_audit(db, actor_type="system" if source == "api" else "human", action="facility.status_reported",
                 entity_type="facility", entity_id=f.id, details={"source": source, "by": reported_by})
    db.commit()
    return st


def latest_status(db: Session) -> dict[int, FacilityStatus]:
    sub = select(FacilityStatus.facility_id, func.max(FacilityStatus.id).label("mid")).group_by(FacilityStatus.facility_id).subquery()
    rows = db.scalars(select(FacilityStatus).join(sub, FacilityStatus.id == sub.c.mid))
    return {r.facility_id: r for r in rows}


def disease_days(db: Session, facility_id: int, today: datetime, days: int = 8) -> list[dict[str, int]]:
    """Daily fever/dengue/diarrhoea counts (latest report per IST day), oldest first; today last."""
    start = (today.astimezone(IST) - timedelta(days=days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
    per_day: dict[str, FacilityStatus] = {}
    for s in db.scalars(select(FacilityStatus).where(FacilityStatus.facility_id == facility_id,
                                                     FacilityStatus.reported_at >= start.astimezone(UTC))
                        .order_by(FacilityStatus.id)):
        per_day[as_utc(s.reported_at).astimezone(IST).date().isoformat()] = s
    out = []
    for i in range(days):
        day = per_day.get((start + timedelta(days=i)).date().isoformat())
        out.append({"fever": (day.fever_cases or 0) if day else 0, "dengue": (day.dengue_cases or 0) if day else 0,
                    "diarrhoea": (day.diarrhoea_cases or 0) if day else 0})
    return out


def registered(db: Session) -> list[Facility]:
    return list(db.scalars(select(Facility).where(Facility.active.is_(True)).order_by(Facility.name)))


def facility_rows(db: Session) -> list[dict[str, Any]]:
    """Registered facilities with their latest report and its age (for the district view and 108)."""
    stale_after = timedelta(hours=get_settings().facility_stale_hours)
    latest = latest_status(db)
    t = now()
    rows = []
    for f in registered(db):
        s = latest.get(f.id)
        age = (t - as_utc(s.reported_at)) if s else None
        fresh = s is not None and age is not None and age <= stale_after
        rows.append({"id": f"reg-{f.id}", "facility_id": f.id, "code": f.code, "name": f.name, "kind": f.kind,
                     "block": f.block, "lat": f.lat, "lon": f.lon, "hfr_id": f.hfr_id, "synthetic": False, "registered": True,
                     "beds_total": f.beds_total, "icu_total": f.icu_total, "ed_capacity": f.ed_capacity,
                     "beds_free": s.beds_free if s else 0, "icu_free": s.icu_free if s else 0,
                     "ed_waiting": s.ed_waiting if s else 0,
                     "reported_at": as_utc(s.reported_at).isoformat() if s else None,
                     "report_age_minutes": round(age.total_seconds() / 60) if age is not None else None,
                     "data_status": "fresh" if fresh else "stale" if s else "missing",
                     "has_update_link": f.update_token_hash is not None,
                     "disease_days": disease_days(db, f.id, t)})
    return rows


# ----------------------------------------------------------------- API keys
def create_api_key(db: Session, user: User, name: str, purpose: str) -> tuple[ApiKey, str]:
    _authorize("integration.manage", user)
    if purpose not in KEY_PURPOSES:
        raise IntegrationError(422, "Unknown purpose")
    if not name.strip():
        raise IntegrationError(422, "Name the system that will use the key, e.g. '108 MP control room'")
    secret = "fp_" + secrets.token_urlsafe(32)
    key = ApiKey(name=name.strip()[:120], purpose=purpose, prefix=secret[:10], key_hash=_hash(secret),
                 created_by_user_id=user.id)
    db.add(key)
    db.flush()
    record_audit(db, actor_type="human", actor_user_id=user.id, action="integration.api_key_created", entity_type="api_key",
                 entity_id=key.id, details={"name": key.name, "purpose": purpose, "prefix": key.prefix})
    db.commit()
    return key, secret


def revoke_api_key(db: Session, user: User, key_id: int) -> ApiKey:
    _authorize("integration.manage", user)
    key = db.get(ApiKey, key_id)
    if key is None:
        raise IntegrationError(404, "Key not found")
    if key.revoked_at is None:
        key.revoked_at = now()
        record_audit(db, actor_type="human", actor_user_id=user.id, action="integration.api_key_revoked",
                     entity_type="api_key", entity_id=key.id, details={"name": key.name})
        db.commit()
    return key


def check_api_key(db: Session, secret: str | None, purpose: str) -> ApiKey:
    if not secret:
        raise IntegrationError(401, "Send the API key in the X-API-Key header")
    key = db.scalar(select(ApiKey).where(ApiKey.key_hash == _hash(secret.strip())))
    if key is None or key.revoked_at is not None:
        raise IntegrationError(401, "Invalid or revoked API key")
    if key.purpose != purpose:
        raise IntegrationError(403, f"This key is for '{KEY_PURPOSES[key.purpose]}', not this API")
    key.last_used_at = now()
    return key


def key_json(k: ApiKey) -> dict[str, Any]:
    return {"id": k.id, "name": k.name, "purpose": k.purpose, "purpose_label": KEY_PURPOSES.get(k.purpose, k.purpose),
            "prefix": k.prefix, "created_at": as_utc(k.created_at).isoformat() if k.created_at else None,
            "last_used_at": as_utc(k.last_used_at).isoformat() if k.last_used_at else None,
            "revoked": k.revoked_at is not None}


# --------------------------------------------------------------------- IHIP
def ihip_sheet(content: dict[str, Any], hospital: str, hfr_id: str | None = None) -> str:
    """CSV with one row per syndrome and day, laid out for keying into or uploading to the IHIP portal.

    Check the columns against the current IHIP template of your state before uploading: IHIP is not an open API.
    """
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["Reporting date", "Health facility", "HFR ID", "Form (S/P/L)", "Condition", "Cases today",
                "Average previous 7 days", "Possible cluster"])
    s = content.get("surveillance") or {}
    for r in s.get("rows", []):
        w.writerow([content.get("day"), hospital, hfr_id or "", r.get("form", ""), r.get("label"), r.get("count"),
                    r.get("avg_previous_7_days") if r.get("avg_previous_7_days") is not None else "",
                    "Yes" if r.get("key") in s.get("flags", []) else "No"])
    return out.getvalue()


# --------------------------------------------------------------------- ABDM
def abdm_status() -> dict[str, Any]:
    s = get_settings()
    return {"mode": s.abdm_mode, "gateway_url": s.abdm_gateway_url, "client_id_set": bool(s.abdm_client_id),
            "client_secret_set": bool(s.abdm_client_secret.get_secret_value()),
            "abha_verification": "mock (test OTP)" if s.abdm_mode == "mock" else "mock until the sandbox OTP flow is enabled"}


async def abdm_check(user: User) -> dict[str, Any]:
    """Ask the ABDM gateway for a session token with the configured client credentials (sandbox)."""
    import httpx

    _authorize("integration.manage", user)
    s = get_settings()
    if s.abdm_mode != "sandbox":
        return {"ok": False, "message": "ABDM_MODE is 'mock': set ABDM_MODE=sandbox, ABDM_CLIENT_ID and ABDM_CLIENT_SECRET in .env."}
    if not s.abdm_client_id or not s.abdm_client_secret.get_secret_value():
        return {"ok": False, "message": "Add ABDM_CLIENT_ID and ABDM_CLIENT_SECRET from your ABDM sandbox registration."}
    url = f"{s.abdm_gateway_url.rstrip('/')}/v0.5/sessions"
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.post(url, json={"clientId": s.abdm_client_id, "clientSecret": s.abdm_client_secret.get_secret_value()})
    except httpx.HTTPError as exc:
        return {"ok": False, "message": f"Could not reach the ABDM gateway ({type(exc).__name__})."}
    ok = r.status_code == 200 and "accessToken" in (r.json() if r.headers.get("content-type", "").startswith("application/json") else {})
    return {"ok": ok, "status": r.status_code,
            "message": "Connected: the ABDM gateway issued a session token." if ok
            else f"The ABDM gateway answered {r.status_code}: check the client ID and secret, and the gateway URL."}
