"""CLI: run the synthetic hospital simulator.

From ``backend/``:   python -m sim.run --policy baseline --days 7 --speed 360
From the repo root:  python -m backend.sim.run --policy flowpilot --days 7 --speed 0

``--speed`` is simulated seconds per real second: 360 means one simulated hour
takes 10 real seconds; 0 runs as fast as possible. ``--policy both`` runs
baseline then FlowPilot with the same seed and prints a side-by-side table.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date
from pathlib import Path


def _bootstrap() -> None:
    """Make ``backend.*`` importable and share .env/DB with the API."""
    repo_root = Path(__file__).resolve().parents[2]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    # Run from the repo root so ``.env`` and the relative SQLite path resolve
    # to the same files the API uses.
    if Path.cwd().resolve() == repo_root / "backend":
        os.chdir(repo_root)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="python -m sim.run", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--policy", choices=("baseline", "flowpilot", "both"), default="baseline")
    p.add_argument("--days", type=float, default=7.0, help="simulated days (default 7)")
    p.add_argument("--speed", type=float, default=360.0,
                   help="sim seconds per real second; 360 => 1 sim hour = 10 s; 0 = max speed")
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--start-date", type=date.fromisoformat, default=None,
                   help="first simulated day, YYYY-MM-DD (default: today, IST)")
    p.add_argument("--dengue-surge", action="store_true", help="enable the monsoon dengue surge")
    p.add_argument("--surge-start-day", type=float, default=1.0,
                   help="day the surge begins ramping up (reaches full strength 2 days later)")
    p.add_argument("--ed-per-day", type=float, default=None, help="mean ED arrivals/day")
    p.add_argument("--opd-per-day", type=float, default=None, help="mean OPD visits/day")
    p.add_argument("--absence-rate", type=float, default=None, help="staff absence probability")
    p.add_argument("--metrics-out", type=Path, default=None, help="write metrics JSON here")
    p.add_argument("--quiet", action="store_true")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    _bootstrap()
    from backend.sim.config import SimConfig
    from backend.sim.runner import format_metrics_table, run_simulation

    args = parse_args(argv)
    policies = ("baseline", "flowpilot") if args.policy == "both" else (args.policy,)
    results = []
    for policy in policies:
        kwargs = dict(policy=policy, days=args.days, speed=args.speed, seed=args.seed,
                      dengue_surge=args.dengue_surge, surge_start_day=args.surge_start_day,
                      quiet=args.quiet)
        if args.start_date:
            kwargs["start_date"] = args.start_date
        if args.ed_per_day is not None:
            kwargs["ed_daily_mean"] = args.ed_per_day
        if args.opd_per_day is not None:
            kwargs["opd_daily_mean"] = args.opd_per_day
        if args.absence_rate is not None:
            kwargs["staff_absence_rate"] = args.absence_rate
        result = run_simulation(SimConfig(**kwargs))
        result["metrics"]["policy"] = policy
        results.append(result)
        if result["status"] == "interrupted":
            break

    print()
    print(format_metrics_table(results))
    print("\nRuns: " + ", ".join(f"{r['run_id']} ({r['status']}, hospital_id={r['hospital_id']})"
                                 for r in results))
    if args.metrics_out:
        args.metrics_out.write_text(json.dumps(results, indent=2, default=str))
        print(f"Metrics written to {args.metrics_out}")
    return 0 if all(r["status"] == "completed" for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
