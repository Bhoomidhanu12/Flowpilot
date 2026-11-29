# Staffing

Goal: When someone is absent, suggest replacements that keep ratios safe; the MS approves.

Users: MS: `/staffing`.

Inputs: Roster by ward and shift, ward loads, staff hours this week, rest since last shift.

Outputs: Up to 3 suggestions (redeploy or call in) with ratio before/after.

Must:
- Same role; ICU only ICU-trained.
- Weekly hours cap and ≥8 h rest.
- A donor ward never goes over its own ratio.

Approval: `staffing.approve_replacement` (MS/admin)

Acceptance tests:
- [eval] staffing/icu_needs_icu_staff — skill match
- [eval] staffing/weekly_cap_respected — hours cap
- [eval] staffing/donor_ward_not_overloaded — donor ratio
- [test] backend/tests/test_operations.py::test_staffing_absence_suggestion_and_approval — mark absent → approve → notify
