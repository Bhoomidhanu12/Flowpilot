"""CMHO district view: facilities, capacity, disease heat, surge alerts, 108 recommendations.

This hospital uses its own live numbers. Other facilities come from the CMHO's facility register and their
latest capacity reports (docs/specs/14-integrations.md); only while the register is empty does the map show
SYNTHETIC example facilities, generated deterministically per hour. 108 recommendations never use stale or
missing capacity, and FlowPilot never dispatches an ambulance itself.
"""

from __future__ import annotations

import math
import random
from collections import Counter
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.agents.bed_agent import IST
from backend.models import Encounter, Event
from backend.services.hospital_state import HospitalContext, bed_board

# (id, name, kind, lat, lon, beds, icu_beds, ed_capacity, surge_profile)
SYNTHETIC = [
    ("vijaynagar", "Vijay Nagar Urban Hospital (synthetic)", "Urban hospital", 22.7533, 75.8937, 80, 8, 12, None),
    ("rau", "Rau Sub-District Hospital (synthetic)", "Sub-district hospital", 22.6355, 75.8110, 100, 6, 14, None),
    ("mhow", "Mhow CHC (synthetic)", "Community health centre", 22.5524, 75.7570, 60, 4, 8, None),
    ("sanwer", "Sanwer CHC (synthetic)", "Community health centre", 22.9746, 75.8273, 40, 2, 6, "dengue"),
    ("hatod", "Hatod CHC (synthetic)", "Community health centre", 22.7930, 75.7380, 40, 0, 6, None),
    ("depalpur", "Depalpur CHC (synthetic)", "Community health centre", 22.8510, 75.5420, 40, 0, 6, None),
    ("betma", "Betma PHC (synthetic)", "Primary health centre", 22.6850, 75.6120, 20, 0, 4, None),
]
LIVE = ("district", "FlowPilot District Hospital, Indore (live simulation)", "District hospital", 22.7196, 75.8577)
INDORE_CENTRE = (22.7196, 75.8577)
DISEASES = ("fever", "dengue", "diarrhoea")
SURGE_RATIO, SURGE_MIN = 1.8, 8
PICKUP_PRESETS = {
    "Sanwer village": (22.99, 75.84), "Depalpur": (22.85, 75.55), "Mhow cantonment": (22.55, 75.76),
    "Khajrana, Indore": (22.735, 75.905), "Betma": (22.69, 75.62),
}


def haversine_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(h))


def _synthetic_status(fid: str, beds: int, icu: int, ed_cap: int, profile: str | None, ctx: HospitalContext) -> dict[str, Any]:
    hour = ctx.now.astimezone(IST).strftime("%Y%m%d%H")
    rng = random.Random(f"{fid}:{hour}")
    occ = rng.uniform(0.7, 0.97)
    icu_free = rng.randint(0, icu) if icu else 0
    ed_waiting = rng.randint(0, ed_cap)
    days = []
    for k in range(7, -1, -1):  # 7 previous days + today
        drng = random.Random(f"{fid}:{(ctx.now - timedelta(days=k)).astimezone(IST):%Y%m%d}")
        base = {"fever": drng.randint(4, 10) * beds // 40 + 1, "dengue": drng.randint(0, 3), "diarrhoea": drng.randint(1, 5)}
        if profile == "dengue" and k <= 2:
            base["dengue"] += (3 - k) * 6
            base["fever"] += (3 - k) * 7
        days.append(base)
    return {"beds_total": beds, "beds_free": max(0, round(beds * (1 - occ))), "icu_total": icu, "icu_free": icu_free,
            "ed_waiting": ed_waiting, "ed_capacity": ed_cap, "disease_days": days}


def _live_status(db: Session, ctx: HospitalContext) -> dict[str, Any]:
    board = bed_board(db, ctx)
    icu = next((w for w in board["wards"] if w["ward_type"] == "icu"), None)
    ed_waiting = len(list(db.scalars(select(Encounter.id).where(
        Encounter.hospital_id == ctx.hospital.id, Encounter.type == "ed", Encounter.ended_at.is_(None)))))
    days = []
    day0 = ctx.now.astimezone(IST).replace(hour=0, minute=0, second=0, microsecond=0)
    for k in range(7, -1, -1):
        s, e = day0 - timedelta(days=k), day0 - timedelta(days=k) + timedelta(days=1)
        counts = Counter(ev.payload.get("presenting_complaint") for ev in db.scalars(select(Event).where(
            Event.correlation_id == ctx.scope, Event.event_type == "ed.arrival",
            Event.published_at >= s.astimezone(ctx.now.tzinfo), Event.published_at < e.astimezone(ctx.now.tzinfo))))
        days.append({"fever": counts.get("fever", 0) + counts.get("febrile_dengue_like", 0),
                     "dengue": counts.get("febrile_dengue_like", 0), "diarrhoea": counts.get("gastro", 0)})
    return {"beds_total": board["summary"]["total"], "beds_free": board["summary"]["by_status"].get("free", 0),
            "icu_total": len(icu["beds"]) if icu else 0, "icu_free": icu["counts"]["free"] if icu else 0,
            "ed_waiting": ed_waiting, "ed_capacity": 40, "disease_days": days}


def _surge(days: list[dict[str, int]]) -> list[dict[str, Any]]:
    today, history = days[-1], [d for d in days[:-1] if sum(d.values())]
    out = []
    for disease in ("dengue", "fever"):
        base = sum(d[disease] for d in history) / len(history) if history else 0
        if today[disease] >= SURGE_MIN and today[disease] >= SURGE_RATIO * max(base, 1):
            out.append({"disease": disease, "today": today[disease], "baseline": round(base, 1)})
    return out


def source(db: Session) -> str:
    """'register' once the CMHO has registered any facility; 'synthetic' only while the register is empty."""
    from backend.services.integrations import registered

    return "register" if registered(db) else "synthetic"


def facilities(db: Session, ctx: HospitalContext) -> list[dict[str, Any]]:
    from backend.services.integrations import facility_rows

    rows = [{"id": LIVE[0], "name": ctx.hospital.name.split(" [")[0], "kind": LIVE[2], "lat": LIVE[3], "lon": LIVE[4],
             "synthetic": False, "registered": False, "data_status": "fresh", "report_age_minutes": 0,
             **_live_status(db, ctx)}]
    registry = facility_rows(db)
    if registry:  # real data first: synthetic facilities only while the register is empty
        rows += registry
    else:
        for fid, name, kind, lat, lon, beds, icu, ed_cap, profile in SYNTHETIC:
            rows.append({"id": fid, "name": name, "kind": kind, "lat": lat, "lon": lon, "synthetic": True,
                         "registered": False, "data_status": "synthetic", "report_age_minutes": None,
                         **_synthetic_status(fid, beds, icu, ed_cap, profile, ctx)})
    for r in rows:
        r["ed_load"] = ("unknown" if not r["ed_capacity"] else  # capacity not known yet: never guess a load
                        "high" if r["ed_waiting"] >= 0.75 * r["ed_capacity"] else
                        "medium" if r["ed_waiting"] >= 0.4 * r["ed_capacity"] else "low")
        r["disease_today"] = r["disease_days"][-1]
        r["disease_7d"] = {d: sum(day[d] for day in r["disease_days"][:-1]) for d in DISEASES}
        r["surge"] = _surge(r["disease_days"])
    return rows


def overview(db: Session, ctx: HospitalContext) -> dict[str, Any]:
    rows = facilities(db, ctx)
    alerts = [{"facility": r["name"], **s, "text": f"{s['disease'].capitalize()} surge at {r['name']}: {s['today']} today "
               f"vs a daily average of {s['baseline']}"} for r in rows for s in r["surge"]]
    totals = {"beds_free": sum(r["beds_free"] for r in rows), "icu_free": sum(r["icu_free"] for r in rows),
              "facilities": len(rows), "high_ed_load": sum(r["ed_load"] == "high" for r in rows)}
    return {"as_of": ctx.now.isoformat(), "facilities": rows, "alerts": alerts, "totals": totals,
            "pickup_presets": [{"name": k, "lat": v[0], "lon": v[1]} for k, v in PICKUP_PRESETS.items()],
            "source": source(db),
            "note": ("Facilities from the CMHO register, with their last reported numbers; stale or missing reports are marked."
                     if source(db) == "register" else
                     "No facilities registered yet: other facilities are synthetic examples. Add real ones under District → Facilities.")}


def ambulance(db: Session, ctx: HospitalContext, lat: float, lon: float, need: str) -> dict[str, Any]:
    """MOCK 108 dispatch: nearest facility with the needed capacity, by estimated travel time."""
    rows = facilities(db, ctx)
    pickup = (lat, lon)
    options = []
    for r in rows:
        known = r.get("data_status") in ("fresh", "synthetic")  # never route on stale or missing capacity
        ok = known and (r["icu_free"] > 0 if need == "icu" else r["beds_free"] > 0 if need == "bed" else r["ed_load"] != "high")
        km = haversine_km(pickup, (r["lat"], r["lon"])) * 1.3  # road factor
        urban = haversine_km(pickup, INDORE_CENTRE) < 10 and haversine_km((r["lat"], r["lon"]), INDORE_CENTRE) < 10
        eta = 8 + km / (25 if urban else 45) * 60  # 8 min dispatch + travel
        options.append({"facility_id": r["id"], "facility": r["name"], "lat": r["lat"], "lon": r["lon"],
                        "road_km": round(km, 1), "eta_minutes": round(eta), "has_capacity": ok,
                        "icu_free": r["icu_free"], "beds_free": r["beds_free"], "ed_load": r["ed_load"],
                        "data_status": r.get("data_status"), "report_age_minutes": r.get("report_age_minutes")})
    options.sort(key=lambda o: (not o["has_capacity"], o["eta_minutes"]))
    best = options[0] if options and options[0]["has_capacity"] else None
    nearest = min(options, key=lambda o: o["eta_minutes"])
    unit = f"108-IND-{random.Random(f'{lat:.3f}{lon:.3f}').randint(10, 99)}"
    skipped = nearest if best and nearest["facility_id"] != best["facility_id"] and not nearest["has_capacity"] else None
    unknown = [o for o in options if o["data_status"] in ("stale", "missing")]
    synthetic = source(db) == "synthetic"
    return {"mock": synthetic, "data_source": source(db), "need": need, "pickup": {"lat": lat, "lon": lon},
            "ambulance": unit if synthetic else None,
            "recommended": best, "alternatives": [o for o in options if o["has_capacity"] and o is not best][:3],
            "nearest_without_capacity": skipped,
            "capacity_unknown": [{"facility": o["facility"], "eta_minutes": o["eta_minutes"], "data_status": o["data_status"]}
                                 for o in unknown][:5],
            "note": ("Recommendation only: the 108 control room dispatches. Based on the facilities' latest reports."
                     if not synthetic else "Example facilities (none registered yet). No real ambulance is requested.")}
