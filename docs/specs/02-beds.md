# Bed board and forecast

Goal: Live bed status per ward and the number of beds likely to free in 2/4/8 hours.

Users: Bed manager, nurses: `/beds`.

Inputs: Beds, discharge orders, departure history (no patient names to the forecast).

Outputs: Board JSON per ward; per-bed probability of freeing by each horizon; ED patients waiting for a bed.

Must:
- Forecasts are probabilities from history, not promises; night departures are rare.
- Only bed staff change bed status (role-checked).

Approval: — (bed status changes are human actions, audited)

Acceptance tests:
- [test] backend/tests/test_beds.py::test_forecast_uses_history_and_respects_no_night_departures — forecast from history
- [test] backend/tests/test_beds.py::test_roles_are_enforced — roles enforced
- [test] backend/tests/test_beds.py::test_patient_left_creates_cleaning_task_then_clean_closes_it — departure → cleaning task
