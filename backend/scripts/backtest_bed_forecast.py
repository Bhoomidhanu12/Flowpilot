"""Backtest the bed agent's 2/4/8-hour forecast against simulated outcomes.

Runs the simulator in memory, asks the bed agent for a forecast every few
simulated hours (from the database, exactly as the API does), and compares the
expected number of beds freeing with what actually happened.

    python -m backend.scripts.backtest_bed_forecast --policy baseline --days 5
"""

from __future__ import annotations

import argparse
import statistics
from dataclasses import dataclass
from datetime import date

import simpy
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.agents.bed_agent import HORIZONS_HOURS, bed_agent
from backend.models import Base, SimRun
from backend.services.hospital_state import context_for, forecast_inputs
from backend.sim.config import MINUTES_PER_DAY, SimConfig
from backend.sim.hospital import SimHospital
from backend.sim.policies import make_policy
from backend.sim.writer import SimWriter


@dataclass
class HorizonScore:
    hours: int
    expected_per_check: float
    actual_per_check: float
    mean_abs_error: float
    brier: float

    def __str__(self) -> str:
        return (f"{self.hours}h: expected {self.expected_per_check:5.1f}, actual "
                f"{self.actual_per_check:5.1f} beds per check | MAE {self.mean_abs_error:4.1f} "
                f"| Brier {self.brier:.3f}")


def backtest(policy: str = "baseline", days: float = 5, seed: int = 11,
             every_hours: int = 3, warmup_days: float = 1) -> list[HorizonScore]:
    engine = create_engine("sqlite://", poolclass=StaticPool,
                           connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    config = SimConfig(policy=policy, days=days, speed=0, seed=seed,
                       start_date=date(2026, 8, 17), quiet=True)
    run_id = f"backtest-{policy}"
    env = simpy.Environment()
    writer = SimWriter(session, run_id=run_id, policy=policy, start=config.start_datetime)
    hospital = SimHospital(env, config, writer, make_policy(config), run_id=run_id)
    hospital_row = hospital.setup()
    session.add(SimRun(run_id=run_id, hospital_id=hospital_row.id, policy=policy, seed=seed,
                       config=config.to_json(), sim_start=writer.at_utc(0),
                       sim_end=writer.at_utc(config.horizon_minutes)))
    writer.commit()

    freed: list[tuple[float, int]] = []
    writer.listeners.append(
        lambda et, t, p: freed.append((t, p["bed_id"]))
        if et == "bed.status_changed" and p["new"] == "free" else None)
    hospital.start()

    checks = []
    last_check = config.horizon_minutes - max(HORIZONS_HOURS) * 60
    t = warmup_days * MINUTES_PER_DAY
    while t <= last_check:
        env.run(until=t)
        writer.event("sim.backtest_tick", t)  # moves the hospital clock to t
        writer.commit()
        ctx = context_for(session, hospital_row)
        beds, history = forecast_inputs(session, ctx)
        checks.append((t, bed_agent.forecast(beds, ctx.now, history)))
        t += every_hours * 60
    env.run(until=config.horizon_minutes)
    session.close()

    scores = []
    for hours in HORIZONS_HOURS:
        errors, expected_total, actual_total, brier = [], 0.0, 0, []
        for t0, fc in checks:
            actual = {bed for at, bed in freed if t0 < at <= t0 + hours * 60}
            universe = {f.bed_id for f in fc.beds}
            expected = sum(f.probabilities[hours] for f in fc.beds)
            hits = len(actual & universe)
            expected_total += expected
            actual_total += hits
            errors.append(abs(expected - hits))
            brier.extend((f.probabilities[hours] - (f.bed_id in actual)) ** 2 for f in fc.beds)
        scores.append(HorizonScore(hours, expected_total / len(checks), actual_total / len(checks),
                                   statistics.mean(errors), statistics.mean(brier)))
    return scores


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--policy", choices=("baseline", "flowpilot"), default="baseline")
    parser.add_argument("--days", type=float, default=5)
    parser.add_argument("--seed", type=int, default=11)
    parser.add_argument("--every-hours", type=int, default=3)
    args = parser.parse_args()
    for score in backtest(args.policy, args.days, args.seed, args.every_hours):
        print(f"{args.policy:9} {score}")


if __name__ == "__main__":
    main()
