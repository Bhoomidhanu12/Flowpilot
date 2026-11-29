"""Run one simulation and persist its rows, events, and metrics."""

from __future__ import annotations

import secrets
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import simpy
import simpy.rt
from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.models import Base, SimRun
from backend.sim.agents import AgentSuite
from backend.sim.config import MINUTES_PER_DAY, SimConfig
from backend.sim.hospital import SimHospital
from backend.sim.policies import make_policy
from backend.sim.writer import SimWriter


def run_simulation(
    config: SimConfig,
    *,
    session_factory: Callable[[], Session] | None = None,
    agents: AgentSuite | None = None,
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Simulate ``config.days`` days, writing to the database as it goes.

    With ``config.speed > 0`` the run is paced in real time
    (``speed`` simulated seconds per wall-clock second); with 0 it runs as fast
    as possible. Returns ``{"run_id", "hospital_id", "status", "metrics"}``.
    """
    if session_factory is None:
        from backend.services.database import SessionLocal, engine

        Base.metadata.create_all(bind=engine)
        session_factory = SessionLocal
    log = log or (lambda msg: None if config.quiet else print(msg, flush=True))

    run_id = f"{config.policy[:2]}-{datetime.now(UTC):%Y%m%d%H%M%S}-{secrets.token_hex(2)}"
    if config.speed > 0:
        # Sim time is in minutes: one sim minute takes 60/speed real seconds.
        env: simpy.Environment = simpy.rt.RealtimeEnvironment(factor=60.0 / config.speed, strict=False)
    else:
        env = simpy.Environment()

    session = session_factory()
    _enable_wal(session)
    writer = SimWriter(session, run_id=run_id, policy=config.policy, start=config.start_datetime)
    policy = make_policy(config, agents)
    hospital = SimHospital(env, config, writer, policy, run_id=run_id)
    hospital_row = hospital.setup()
    sim_run = writer.create(SimRun(
        run_id=run_id, hospital_id=hospital_row.id, policy=config.policy, status="running",
        seed=config.seed, config=config.to_json(),
        sim_start=writer.at_utc(0), sim_end=writer.at_utc(config.horizon_minutes),
    ))
    writer.event("sim.run_started", 0, hospital_id=hospital_row.id, config=config.to_json())
    writer.commit()
    hospital.start()
    env.process(_progress(hospital, log))

    pace = "as fast as possible" if config.speed == 0 else (
        f"x{config.speed:g} (1 sim hour = {3600 / config.speed:.1f} s)")
    log(f"[{run_id}] policy={config.policy} days={config.days:g} speed={pace} "
        f"seed={config.seed} surge={'on' if config.dengue_surge else 'off'} "
        f"hospital_id={hospital_row.id}")

    status = "completed"
    try:
        if isinstance(env, simpy.rt.RealtimeEnvironment):
            env.sync()  # don't count seeding time against the real-time clock
        env.run(until=config.horizon_minutes)
    except KeyboardInterrupt:
        status = "interrupted"
        log(f"[{run_id}] interrupted at sim minute {env.now:.0f}; saving metrics")
    except Exception:
        status = "failed"
        raise
    finally:
        try:
            if status == "failed":
                session.rollback()
            metrics = hospital.metrics.summary()
            metrics["events_written"] = dict(sorted(writer.event_counts.items()))
            metrics["simulated_minutes"] = round(env.now, 1)
            sim_run.status = status
            sim_run.metrics = metrics
            sim_run.finished_at = datetime.now(UTC)
            session.add(sim_run)
            writer.event("sim.run_finished", env.now, status=status, summary=_headline(metrics))
            writer.commit()
        finally:
            session.close()
    return {"run_id": run_id, "hospital_id": hospital_row.id, "status": status, "metrics": metrics}


def _enable_wal(session: Session) -> None:
    """Let the API read while the simulator writes (file-backed SQLite only)."""
    bind = session.get_bind()
    if bind.dialect.name == "sqlite" and bind.url.database not in (None, "", ":memory:"):
        session.execute(text("PRAGMA journal_mode=WAL"))
        session.commit()


def _progress(h: SimHospital, log: Callable[[str], None]):
    every = 6 * 60
    while True:
        yield h.env.timeout(every)
        t = h.env.now
        occ = h.occupancy()
        total = sum(sum(c.values()) for c in occ.values())
        occupied = sum(c.get("occupied", 0) + c.get("freeing", 0) for c in occ.values())
        m = h.metrics
        log(f"  day {int(t // MINUTES_PER_DAY) + 1} {int(t % MINUTES_PER_DAY) // 60:02d}:00 | "
            f"ED arrivals {m.ed_arrivals:>5} (in ED {h.ed_census:>3}) | OPD {m.opd_visits:>6} | "
            f"beds {100 * occupied / total:5.1f}% | waiting for bed {len(h.waiting):>3} | "
            f"discharges {m.discharges:>4}")


def _headline(metrics: dict[str, Any]) -> dict[str, Any]:
    ed, ipd = metrics["ed"], metrics["ipd"]
    return {
        "ed_arrivals": ed["arrivals"],
        "ed_door_to_doctor_median": ed["door_to_doctor"].get("median"),
        "ed_boarding_median": ed["boarding_time"].get("median"),
        "lwbs_rate": ed["lwbs_rate"],
        "opd_visits": metrics["opd"]["visits"],
        "discharges": ipd["discharges"],
        "discharge_order_to_departure_median": ipd["discharge_order_to_departure"].get("median"),
        "discharges_before_noon_pct": ipd["discharges_before_noon_pct"],
        "bed_turnaround_median": ipd["bed_turnaround"].get("median"),
        "mean_occupancy_pct": metrics["capacity"]["mean_occupancy_pct"],
    }


COMPARISON_ROWS = (
    ("ED arrivals", ("ed", "arrivals")),
    ("ED door-to-doctor, median (min)", ("ed", "door_to_doctor", "median")),
    ("ED door-to-doctor, p90 (min)", ("ed", "door_to_doctor", "p90")),
    ("ED left without being seen (%)", ("ed", "lwbs_rate")),
    ("ED boarding, median (min)", ("ed", "boarding_time", "median")),
    ("ED boarding, p90 (min)", ("ed", "boarding_time", "p90")),
    ("ED length of stay, median (min)", ("ed", "length_of_stay", "median")),
    ("OPD visits", ("opd", "visits")),
    ("OPD wait, median (min)", ("opd", "wait_all", "median")),
    ("OPD wait, p90 (min)", ("opd", "wait_all", "p90")),
    ("OPD worst department p90 (min)", ("opd", "worst_department_p90")),
    ("OPD patients not seen by 17:00", ("opd", "not_seen_by_close")),
    ("Admissions", ("ipd", "admissions")),
    ("Overflow placements", ("ipd", "overflow_placements")),
    ("Elective admit wait, median (min)", ("ipd", "elective_admit_wait", "median")),
    ("Discharges", ("ipd", "discharges")),
    ("Discharge order -> departure, median (min)", ("ipd", "discharge_order_to_departure", "median")),
    ("Discharges before noon (%)", ("ipd", "discharges_before_noon_pct")),
    ("Discharges before 2 pm (%)", ("ipd", "discharges_before_2pm_pct")),
    ("Median departure hour", ("ipd", "median_departure_hour")),
    ("Overnight discharge delays", ("ipd", "overnight_discharge_delays")),
    ("Bed turnaround, median (min)", ("ipd", "bed_turnaround", "median")),
    ("Mean bed occupancy (%)", ("capacity", "mean_occupancy_pct")),
    ("Peak waiting for a bed", ("capacity", "peak_boarding_queue")),
    ("Staff shifts absent / rostered", None),
    ("Absent shifts covered", ("staff", "covers_filled")),
)


def _dig(d: dict[str, Any], path: tuple[str, ...]) -> Any:
    for key in path:
        if not isinstance(d, dict):
            return None
        d = d.get(key)
    return d


def format_metrics_table(results: list[dict[str, Any]]) -> str:
    """Render one column per run for the rows in ``COMPARISON_ROWS``."""
    headers = [r["metrics"].get("policy", r["run_id"]) for r in results]
    lines = [f"{'Metric':<44}" + "".join(f"{h:>16}" for h in headers)]
    lines.append("-" * len(lines[0]))
    for label, path in COMPARISON_ROWS:
        cells = []
        for r in results:
            m = r["metrics"]
            if path is None:
                value = f"{m['staff']['shifts_absent']}/{m['staff']['shifts_rostered']}"
            else:
                value = _dig(m, path)
                if label.endswith("(%)") and path[-1] == "lwbs_rate" and value is not None:
                    value = round(100 * value, 1)
            cells.append(f"{'-' if value is None else value!s:>16}")
        lines.append(f"{label:<44}" + "".join(cells))
    return "\n".join(lines)


if __name__ == "__main__":  # pragma: no cover
    sys.exit("Use: python -m sim.run (from backend/) or python -m backend.sim.run")
