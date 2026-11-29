"""Before/after evaluation: 7 simulated days under baseline and FlowPilot, same seed.

Both runs share the simulator's patient RNG streams (common random numbers),
so they face identical arrivals, needs and staff absences; only operational
decisions differ. Runs happen in an in-memory database so the demo database is
not bloated; only the summary is stored (``evaluations`` table).
"""

from __future__ import annotations

from datetime import date
from statistics import median
from typing import Any

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from backend.models import Base, Evaluation, ScribeSession
from backend.services.config import get_settings
from backend.sim.config import SimConfig
from backend.sim.runner import run_simulation

# (key, label, path into metrics, stat, unit, lower_is_better)
METRICS = [
    ("ed_to_bed_mean", "ED-to-bed wait (mean)", ("ed", "boarding_time"), "mean", "min", True),
    ("ed_to_bed_p90", "ED-to-bed wait (90th percentile)", ("ed", "boarding_time"), "p90", "min", True),
    ("hp_ed_to_bed_mean", "High-priority (triage 1–2) ED-to-bed wait (mean)", ("ed", "boarding_time_high_priority"), "mean", "min", True),
    ("hp_ed_to_bed_p90", "High-priority ED-to-bed wait (90th percentile)", ("ed", "boarding_time_high_priority"), "p90", "min", True),
    ("ed_door_to_doctor", "ED door-to-doctor (median)", ("ed", "door_to_doctor"), "median", "min", True),
    ("opd_wait_mean", "OPD wait (mean)", ("opd", "wait_all"), "mean", "min", True),
    ("opd_wait_p90", "OPD wait (90th percentile)", ("opd", "wait_all"), "p90", "min", True),
    ("occupancy", "Bed occupancy (mean)", ("capacity", "mean_occupancy_pct"), None, "%", None),
    ("order_to_bed_ready", "Discharge order to bed ready (mean)", ("ipd", "discharge_order_to_bed_ready"), "mean", "min", True),
    ("order_to_bed_ready_p90", "Discharge order to bed ready (90th percentile)", ("ipd", "discharge_order_to_bed_ready"), "p90", "min", True),
    ("lwbs", "ED left without being seen", ("ed", "lwbs_rate"), None, "%", True),
    ("before_noon", "Discharges before noon", ("ipd", "discharges_before_noon_pct"), None, "%", False),
]


def _get(metrics: dict[str, Any], path: tuple[str, ...], stat: str | None):
    v: Any = metrics
    for p in path:
        v = (v or {}).get(p)
    if stat:
        v = (v or {}).get(stat)
    return v


MIN_REAL_SECONDS = 60  # faster sign-offs are scripted demo runs, not real documentation


def documentation_time(db: Session | None) -> dict[str, Any]:
    manual = get_settings().scribe_manual_note_minutes
    measured = []
    if db is not None:
        seconds = [s.start_to_sign_seconds or 0 for s in db.scalars(select(ScribeSession).where(ScribeSession.status == "signed"))]
        measured = [x / 60 for x in seconds if x >= MIN_REAL_SECONDS]
    return {"key": "documentation", "label": "Documentation time per note", "unit": "min", "lower_is_better": True,
            "baseline": manual, "flowpilot": round(median(measured), 1) if measured else None,
            "source": (f"baseline = configured manual estimate ({manual:g} min, SCRIBE_MANUAL_NOTE_MINUTES); "
                       f"FlowPilot = measured Start→Sign median of {len(measured)} signed scribe notes "
                       "(sign-offs under 1 min, i.e. scripted demo runs, excluded)")
            if measured else "No signed scribe notes yet: sign a note on /doctor to measure."}


def run_evaluation(days: float = 7, seed: int = 42, dengue_surge: bool = False, db: Session | None = None) -> dict[str, Any]:
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    runs = {}
    for policy in ("baseline", "flowpilot"):
        r = run_simulation(SimConfig(policy=policy, days=days, speed=0, seed=seed, dengue_surge=dengue_surge,
                                     start_date=date(2026, 8, 17), quiet=True), session_factory=factory)
        runs[policy] = r["metrics"]
    engine.dispose()
    rows = []
    for key, label, path, stat, unit, lower in METRICS:
        b, f = _get(runs["baseline"], path, stat), _get(runs["flowpilot"], path, stat)
        if key == "lwbs":
            b, f = (round(100 * b, 1) if b is not None else None), (round(100 * f, 1) if f is not None else None)
        change = round(100 * (f - b) / b, 1) if b not in (None, 0) and f is not None else None
        rows.append({"key": key, "label": label, "unit": unit, "baseline": b, "flowpilot": f,
                     "change_pct": change, "lower_is_better": lower,
                     "improved": None if lower is None or change is None else (change < 0) == lower})
    doc = documentation_time(db)
    if doc["flowpilot"] is not None:
        doc["change_pct"] = round(100 * (doc["flowpilot"] - doc["baseline"]) / doc["baseline"], 1)
        doc["improved"] = doc["flowpilot"] < doc["baseline"]
    rows.append(doc)
    volumes = {p: {"ed_arrivals": m["ed"]["arrivals"], "opd_visits": m["opd"]["visits"],
                   "admissions": m["ipd"]["admissions"], "discharges": m["ipd"]["discharges"]} for p, m in runs.items()}
    return {"days": days, "seed": seed, "dengue_surge": dengue_surge, "rows": rows, "volumes": volumes,
            "method": ("Same seed for both policies: identical patients, arrivals, needs and staff absences "
                       "(common random numbers); only operational decisions differ. Synthetic data; results show "
                       "the mechanism, not a clinical trial outcome.")}


def save(db: Session, result: dict[str, Any]) -> Evaluation:
    ev = Evaluation(days=result["days"], seed=result["seed"], dengue_surge=result["dengue_surge"], results=result)
    db.add(ev)
    db.commit()
    return ev


def latest(db: Session) -> Evaluation | None:
    return db.scalar(select(Evaluation).order_by(Evaluation.id.desc()).limit(1))
