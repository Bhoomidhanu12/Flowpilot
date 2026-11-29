"""Run the before/after evaluation and store it for /impact.

    python -m backend.scripts.evaluate --days 7 --seed 42 [--dengue-surge]
"""

import argparse

from backend.models import Base
from backend.services.database import SessionLocal, engine
from backend.services.evaluation import run_evaluation, save


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--days", type=float, default=7)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--dengue-surge", action="store_true")
    a = p.parse_args()
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        result = run_evaluation(a.days, a.seed, a.dengue_surge, db)
        ev = save(db, result)
    print(f"{'Metric':<52}{'Baseline':>12}{'FlowPilot':>12}{'Change':>10}")
    for r in result["rows"]:
        ch = f"{r['change_pct']:+.1f}%" if r.get("change_pct") is not None else "—"
        print(f"{r['label']:<52}{str(r['baseline']):>12}{str(r['flowpilot']):>12}{ch:>10}")
    print(f"\nSaved evaluation #{ev.id}. {result['method']}")


if __name__ == "__main__":
    main()
