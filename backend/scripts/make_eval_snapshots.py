"""Save planning snapshots from the simulator as fixed eval scenarios (evals/snapshots/*.json).

    python -m backend.scripts.make_eval_snapshots

Snapshots are synthetic (patient labels are generated names). Re-run only when
the snapshot format changes; evals then use the saved files, so they do not
depend on simulator randomness.
"""

import json
from datetime import date
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.models import Base
from backend.services.hospital_state import resolve_hospital
from backend.services.planning_inputs import Scenario, build_snapshot
from backend.services.plans import snapshot_to_json
from backend.sim.config import SimConfig
from backend.sim.runner import run_simulation

OUT = Path(__file__).resolve().parents[2] / "evals" / "snapshots"
SCENARIOS = {
    "ed_crisis_30_5": Scenario(waiting_patients=30, free_beds=5, doctors_unavailable=2),
    "all_beds_full": Scenario(waiting_patients=20, free_beds=0),
    "live_state": Scenario(),
    "nurse_shortage": Scenario(waiting_patients=15, free_beds=10, nurses_unavailable=6),
}


def main() -> None:
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    r = run_simulation(SimConfig(policy="baseline", days=1.45, speed=0, seed=11, dengue_surge=True,
                                 start_date=date(2026, 8, 17), quiet=True), session_factory=factory)
    OUT.mkdir(parents=True, exist_ok=True)
    with factory() as db:
        ctx = resolve_hospital(db, r["hospital_id"])
        for name, scenario in SCENARIOS.items():
            snap = build_snapshot(db, ctx, scenario)
            (OUT / f"{name}.json").write_text(json.dumps(snapshot_to_json(snap), ensure_ascii=False, indent=1))
            print(f"{name}: {len(snap.patients)} patients, {len(snap.slots)} slots")


if __name__ == "__main__":
    main()
