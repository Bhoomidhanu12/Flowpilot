"""Type-check ratchet: mypy errors may go down, never up.

    python tools/mypy_ratchet.py            # check against tools/mypy-baseline.json
    python tools/mypy_ratchet.py --update   # after fixing errors, lower the baseline

backend/harness/ must have zero errors (strict). Elsewhere each file may not
exceed its recorded count, and new files must be clean. This lets the team
(and AI coding tools) adopt type checking without a 250-error big bang.
"""

import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "tools" / "mypy-baseline.json"


def counts() -> Counter:
    out = subprocess.run([sys.executable, "-m", "mypy", "backend", "evals"], cwd=ROOT, capture_output=True, text=True).stdout
    return Counter(m.group(1) for m in re.finditer(r"^([\w/.-]+\.py):\d+: error:", out, re.M))


def main() -> int:
    now = counts()
    if "--update" in sys.argv:
        BASELINE.write_text(json.dumps(dict(sorted(now.items())), indent=1) + "\n")
        print(f"baseline updated: {sum(now.values())} errors in {len(now)} files")
        return 0
    base = json.loads(BASELINE.read_text()) if BASELINE.exists() else {}
    bad = []
    for f, n in sorted(now.items()):
        limit = 0 if f.startswith("backend/harness/") else base.get(f, 0)
        if n > limit:
            bad.append(f"{f}: {n} errors (allowed {limit})")
    better = sum(base.values()) - sum(now.values())
    if bad:
        print("mypy ratchet FAILED: new type errors\n  " + "\n  ".join(bad))
        print("Run `python -m mypy backend` to see them.")
        return 1
    print(f"mypy ratchet ok: {sum(now.values())} errors (baseline {sum(base.values())})"
          + (f"; {better} fixed, run `make mypy-baseline` to lock that in" if better > 0 else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
