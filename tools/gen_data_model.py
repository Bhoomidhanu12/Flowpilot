"""Generate docs/data-model.md from the SQLAlchemy models (so the doc cannot drift).

    python tools/gen_data_model.py          # write
    python tools/gen_data_model.py --check  # exit 1 if docs/data-model.md is stale (used by tests/CI)
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.models import Base  # noqa: E402

OUT = Path(__file__).resolve().parents[1] / "docs" / "data-model.md"
GROUPS = {
    "Hospital and people": ["hospitals", "wards", "ward_rules", "beds", "bed_capabilities", "users", "user_security", "staff", "shifts",
                            "patients", "patient_precautions"],
    "Patient flow": ["encounters", "triage_assessments", "bed_requests", "tasks", "discharge_checklists"],
    "Planning and approvals": ["plans", "plan_details", "notifications"],
    "Clinical documentation": ["scribe_sessions", "clinical_notes", "medication_orders"],
    "Smart OPD": ["opd_chats", "opd_chat_messages", "opd_registrations", "opd_tokens"],
    "Ward care": ["vitals", "medication_administrations", "lab_orders", "nursing_notes",
                  "nursing_risk_assessments", "handovers"],
    "Reports and evaluation": ["reports", "report_reviews", "incidents", "evaluations"],
    "District and integrations": ["facilities", "facility_status", "api_keys"],
    "Events, audit and harness": ["events", "audit_log", "agent_traces", "sim_runs"],
}


def render() -> str:
    by_name = dict(Base.metadata.tables)
    placed = {n for names in GROUPS.values() for n in names}
    groups = {g: [n for n in names if n in by_name] for g, names in GROUPS.items()}
    other = sorted(set(by_name) - placed)
    if other:
        groups["Other"] = other
    lines = ["# Data model", "",
             "Generated from `backend/models` by `python tools/gen_data_model.py`. Do not edit by hand:",
             "`backend/tests/test_architecture.py` fails if this file is out of date.", "",
             "All data is synthetic. Datetimes are stored in UTC (SQLite drops the timezone; read with `as_utc`).",
             "New columns on existing tables need a migration plan: `create_all` only creates missing tables.", ""]
    for group, names in groups.items():
        if not names:
            continue
        lines += [f"## {group}", ""]
        for n in names:
            t = by_name[n]
            lines += [f"### `{n}`", "", "| column | type | notes |", "| --- | --- | --- |"]
            for c in t.columns:
                notes = []
                if c.primary_key:
                    notes.append("PK")
                for fk in c.foreign_keys:
                    notes.append(f"→ `{fk.column.table.name}.{fk.column.name}`")
                if not c.nullable and not c.primary_key:
                    notes.append("required")
                if c.index or c.unique:
                    notes.append("unique" if c.unique else "indexed")
                lines.append(f"| `{c.name}` | {str(c.type).lower()} | {', '.join(notes)} |")
            checks = sorted(str(con.sqltext) for con in t.constraints if con.__class__.__name__ == "CheckConstraint")
            if checks:
                lines += ["", "Checks: " + "; ".join(f"`{c}`" for c in checks)]
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def main() -> int:
    text = render()
    if "--check" in sys.argv:
        if not OUT.exists() or OUT.read_text() != text:
            print("docs/data-model.md is stale: run `python tools/gen_data_model.py`")
            return 1
        return 0
    OUT.write_text(text)
    print(f"wrote {OUT.relative_to(OUT.parents[1])} ({len(Base.metadata.tables)} tables)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
