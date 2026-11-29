"""Integration endpoints (docs/specs/14-integrations.md).

Outside systems:  /integrations/108/nearest (X-API-Key, purpose 108)
                  /integrations/facilities/{code}/status (X-API-Key, purpose facility_feed)
Facility staff:   /integrations/facility-link/{token} (no login; secret link from the CMHO)
CMHO / admin:     /district/facilities…   Administrator: /admin/api-keys…, /admin/integrations…
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.models import Facility, User
from backend.services import district as district_svc
from backend.services import integrations as svc
from backend.services.audit import record_audit
from backend.services.auth import require_roles
from backend.services.database import get_db
from backend.services.hospital_state import NotFound, resolve_hospital

public_router = APIRouter(prefix="/integrations", tags=["integrations"])
facilities_router = APIRouter(prefix="/district/facilities", tags=["district"])
admin_router = APIRouter(prefix="/admin", tags=["admin"])
DB = Annotated[Session, Depends(get_db)]
Cmho = Annotated[User, Depends(require_roles("cmho", "admin"))]
Admin = Annotated[User, Depends(require_roles("admin"))]


def _run(fn, *args):
    try:
        return fn(*args)
    except svc.IntegrationError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


class StatusBody(BaseModel):
    beds_free: int = Field(ge=0, le=100000)
    icu_free: int = Field(default=0, ge=0, le=10000)
    ed_waiting: int = Field(default=0, ge=0, le=10000)
    fever_cases: int | None = Field(default=None, ge=0, le=10000)
    dengue_cases: int | None = Field(default=None, ge=0, le=10000)
    diarrhoea_cases: int | None = Field(default=None, ge=0, le=10000)
    reported_by: str | None = Field(default=None, max_length=120)
    beds_total: int | None = Field(default=None, ge=0, le=100000)  # only when the register does not know it yet
    icu_total: int | None = Field(default=None, ge=0, le=10000)


# --------------------------------------------------- outside systems (API key)
@public_router.get("/108/nearest")
def nearest_for_108(db: DB, lat: float = Query(ge=21.5, le=24.0), lon: float = Query(ge=74.5, le=77.5),
                    need: Literal["icu", "bed", "ed"] = "icu", x_api_key: str | None = Header(default=None)) -> dict:
    """For the 108 control room: nearest facility with the needed free capacity, by estimated travel time.
    A recommendation only: FlowPilot never dispatches an ambulance."""
    key = _run(svc.check_api_key, db, x_api_key, "108")
    try:
        ctx = resolve_hospital(db, None)
    except NotFound as exc:
        raise HTTPException(503, "No hospital data yet") from exc
    result = district_svc.ambulance(db, ctx, lat, lon, need)
    record_audit(db, actor_type="system", action="integration.108_query", entity_type="api_key", entity_id=key.id,
                 details={"key": key.name, "need": need, "recommended": (result["recommended"] or {}).get("facility_id")})
    db.commit()
    return result


@public_router.post("/facilities/{code}/status")
def facility_feed(code: str, body: StatusBody, db: DB, x_api_key: str | None = Header(default=None)) -> dict:
    """For a facility's own system: report current capacity and today's case counts."""
    key = _run(svc.check_api_key, db, x_api_key, "facility_feed")
    f = db.query(Facility).filter(Facility.code == code.upper(), Facility.active.is_(True)).one_or_none()
    if f is None:
        raise HTTPException(404, "Unknown facility code")
    st = _run(svc.record_status, db, f, body.model_dump(), "api", body.reported_by or key.name)
    return {"ok": True, "facility": f.code, "reported_at": st.reported_at.isoformat()}


# ---------------------------------------------- facility staff (secret link)
@public_router.get("/facility-link/{token}")
def facility_link(token: str, db: DB) -> dict:
    f = _run(svc.facility_by_token, db, token)
    last = svc.latest_status(db).get(f.id)
    return {"facility": {"name": f.name, "code": f.code, "kind": f.kind, "beds_total": f.beds_total,
                         "icu_total": f.icu_total},
            "last": None if last is None else {"reported_at": last.reported_at.isoformat(), "beds_free": last.beds_free,
                                               "icu_free": last.icu_free, "ed_waiting": last.ed_waiting}}


@public_router.post("/facility-link/{token}")
def facility_link_report(token: str, body: StatusBody, db: DB) -> dict:
    f = _run(svc.facility_by_token, db, token)
    st = _run(svc.record_status, db, f, body.model_dump(), "link", body.reported_by)
    return {"ok": True, "reported_at": st.reported_at.isoformat()}


# ------------------------------------------------------------ CMHO / admin
@facilities_router.get("")
def list_facilities(_: Cmho, db: DB) -> dict:
    return {"facilities": svc.facility_rows(db), "stale_after_hours": svc.get_settings().facility_stale_hours,
            "columns": svc.CSV_COLUMNS}


@facilities_router.get("/template.csv", response_class=PlainTextResponse)
def template(_: Cmho) -> str:
    return svc.CSV_TEMPLATE


class FacilityBody(BaseModel):
    code: str = Field(min_length=2, max_length=40)
    name: str = Field(min_length=2, max_length=160)
    kind: str = "Health facility"
    block: str | None = None
    lat: float
    lon: float
    hfr_id: str | None = None
    beds_total: int = Field(default=0, ge=0)
    icu_total: int = Field(default=0, ge=0)
    ed_capacity: int = Field(default=0, ge=0)


@facilities_router.post("")
def add_facility(body: FacilityBody, user: Cmho, db: DB) -> dict:
    f, created = _run(svc.upsert_facility, db, user, body.model_dump())
    record_audit(db, actor_type="human", actor_user_id=user.id, action="facility.saved", entity_type="facility",
                 entity_id=f.id, details={"code": f.code, "created": created})
    db.commit()
    return {"id": f.id, "created": created}


class CsvBody(BaseModel):
    csv: str = Field(min_length=10, max_length=500_000)


@facilities_router.post("/import")
def import_facilities(body: CsvBody, user: Cmho, db: DB) -> dict:
    return _run(svc.import_csv, db, user, body.csv)


@facilities_router.post("/{facility_id}/update-link")
def update_link(facility_id: int, user: Cmho, db: DB) -> dict:
    """New secret update link for the facility (the previous one stops working). Shown once."""
    return {"token": _run(svc.issue_update_link, db, user, facility_id)}


@facilities_router.post("/{facility_id}/status")
def manual_status(facility_id: int, body: StatusBody, user: Cmho, db: DB) -> dict:
    """The CMHO office enters numbers received by phone."""
    f = db.get(Facility, facility_id)
    if f is None:
        raise HTTPException(404, "Facility not found")
    st = _run(svc.record_status, db, f, body.model_dump(), "admin", body.reported_by or user.full_name)
    return {"ok": True, "reported_at": st.reported_at.isoformat()}


# --------------------------------------------------------- administrator
class KeyBody(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    purpose: Literal["108", "facility_feed"]


@admin_router.get("/api-keys")
def list_keys(user: Admin, db: DB) -> dict:
    from sqlalchemy import select

    from backend.models import ApiKey

    return {"keys": [svc.key_json(k) for k in db.scalars(select(ApiKey).order_by(ApiKey.id.desc()))],
            "purposes": [{"id": k, "label": v} for k, v in svc.KEY_PURPOSES.items()]}


@admin_router.post("/api-keys")
def create_key(body: KeyBody, user: Admin, db: DB) -> dict:
    """Returns the key once; only its hash is stored."""
    key, secret = _run(svc.create_api_key, db, user, body.name, body.purpose)
    return {"key": svc.key_json(key), "secret": secret}


@admin_router.post("/api-keys/{key_id}/revoke")
def revoke_key(key_id: int, user: Admin, db: DB) -> dict:
    return {"key": svc.key_json(_run(svc.revoke_api_key, db, user, key_id))}


@admin_router.get("/integrations")
def integration_status(user: Admin, db: DB) -> dict:
    rows = svc.facility_rows(db)
    s = svc.get_settings()
    return {"abdm": svc.abdm_status(), "ihip": {"mode": s.ihip_mode},
            "district": {"source": district_svc.source(db), "facilities": len(rows),
                         "fresh": sum(r["data_status"] == "fresh" for r in rows),
                         "stale_or_missing": sum(r["data_status"] != "fresh" for r in rows)}}


@admin_router.post("/integrations/abdm/check")
async def abdm_check(user: Admin) -> dict:
    try:
        return await svc.abdm_check(user)
    except svc.IntegrationError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
