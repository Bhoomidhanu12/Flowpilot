# Dashboards

Goal: after sign-in everyone lands on a dashboard: a common "Hospital today" view for all staff, and a dashboard for their own role with the numbers and to-dos that role acts on, each linking to the page where the work is done.

Users: every staff role on `/` (home).

Inputs: live hospital state (beds, ED and OPD queues, tasks, plans, reports, handovers, discharge checklists, staffing, district, accounts), all read-only.

Outputs: `GET /api/v1/dashboard` → `{common, role: {role, title, kpis[], todo[], lists[]}}`. A KPI is `{label, value, unit?, note?, status: ok|warn|alert, link}`; a to-do is `{text, count, severity, link}`.

Must:
- Common view for every role: occupancy, free beds, beds freeing in 4 h, ED patients and those waiting for a bed, OPD waiting and median wait, hospital alerts, and the user's own notifications. Counts only: no patient names.
- Each role sees only its own dashboard; data another role owns is never in it:
  - **Doctor:** own unsigned scribe drafts, discharge summaries waiting to be signed, patients likely to go home tomorrow.
  - **Nurse:** handovers to confirm or acknowledge, overdue doses, red-flag patients, open discharge steps (pharmacy, transport), beds to clean.
  - **Bed manager:** free and cleaning beds, ED patients waiting for a bed and the longest wait, beds freeing, bed plans waiting for approval, open cleaning tasks.
  - **Medical superintendent:** approvals waiting (plans, reports, staffing), wards over nurse ratio, staff absent, ED boarding, reports to review.
  - **CMHO:** district free beds and ICU beds, facilities with high ED load, disease surge alerts.
  - **Administrator:** accounts active, waiting for first sign-in, locked, deactivated; AI evaluation pass rate; AI runs with errors today.
- Read-only: the endpoint changes nothing. Numbers come from SQL and the agents' rule code, never from an LLM.
- Works for every role even when a data source is empty (a new hospital): zeros, not errors.

Approval: none (read-only).

Acceptance tests:
- [test] backend/tests/test_dashboards.py::test_every_role_gets_common_and_own_dashboard — all six roles get both views with the right title
- [test] backend/tests/test_dashboards.py::test_role_dashboards_do_not_leak_other_roles_data — e.g. a nurse never receives account data; a doctor sees only their own drafts
- [test] backend/tests/test_dashboards.py::test_common_view_has_no_patient_names — counts only
- [test] backend/tests/test_dashboards.py::test_dashboard_is_read_only_and_works_on_an_empty_hospital — no writes; zeros on a fresh install
