# Auto-reports

Goal: Daily report drafted nightly or on demand; humans review and submit (mock IHIP).

Users: MS, records officer: `/reports`.

Inputs: Day's census, OPD, waits, surveillance counts, quality indicators, incidents.

Outputs: Report JSON + executive summary EN/HI (5–7 bullets), PDF, Excel; status draft → reviewed → submitted.

Must:
- Summary numbers must come from the metrics (S6).
- Submission only after review, by MS/admin (S5).

Approval: `report.review`, `report.submit` (MS/admin)

Acceptance tests:
- [eval] reporting/invented_numbers_rejected — invented numbers ⇒ template
- [eval] reporting/wrong_bullet_count_rejected — schema enforced
- [eval] incident/llm_invented_time_falls_back — incident structuring cannot invent a time
- [test] backend/tests/test_operations.py::test_reports_generate_review_submit_and_export — workflow and exports
