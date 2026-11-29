# External integrations: district facilities, 108, IHIP, ABHA

Goal: connect FlowPilot to the systems outside the hospital as far as possible without outside credentials, and make each connection switch on by configuration the day credentials arrive.

Users: CMHO and administrator (`/district/facilities`, `/admin`), facility staff (no-login update link), the 108 operator's software (API), the medical superintendent (IHIP upload).

Inputs:
- **District facility register**: CSV import (`code,name,kind,block,lat,lon,hfr_id,beds_total,icu_total,ed_capacity`) or one at a time.
- **Facility capacity**: beds free, ICU beds free, ED waiting, and today's fever, dengue and diarrhoea cases, through (a) a per-facility update link (secret token, no login), (b) the facility-feed API with an API key, or (c) CSV.
- **108**: pickup latitude/longitude and need (ICU bed, any bed, emergency).
- **IHIP**: the reviewed daily report; the acknowledgement number from the IHIP portal.
- **ABDM**: client ID and secret from ABDM sandbox registration.

Outputs: district view and 108 recommendations from real reported numbers; an IHIP upload sheet; a stored IHIP acknowledgement; an ABDM connection check.

Must:
- Real data first: once any facility is registered, the district view and 108 use only registered facilities plus this hospital's live numbers; synthetic facilities appear only while the register is empty, and the page says which source it shows.
- Freshness: every facility shows when it last reported. A report older than `FACILITY_STALE_HOURS` (default 12) is marked stale, and 108 never sends a patient to a facility on stale or missing capacity (it is listed as "capacity unknown").
- Secrets: API keys and facility update tokens are random, shown once, stored only as SHA-256 hashes, revocable; every use is audited with the key's name (never the key).
- 108 API answers only with a valid, unrevoked key of purpose `108`; it recommends, it never dispatches.
- IHIP: with `IHIP_MODE=manual`, "submit" requires the acknowledgement number from the IHIP portal (no invented reference); `mock` keeps the old behaviour for presentations.
- ABHA: with `ABDM_MODE=mock` (default) nothing leaves FlowPilot. With `ABDM_MODE=sandbox` and credentials, the administrator can test the gateway session; ABHA verification stays on the mock until the sandbox OTP flow is enabled, and the screen says so.
- Every change to facilities, keys or settings goes through the approval gate (`facility.manage`, `integration.manage`).

Approval: `facility.manage` (CMHO, administrator), `integration.manage` (administrator).

Acceptance tests:
- [test] backend/tests/test_integrations.py::test_facility_register_import_and_update_link — CSV import, update by token, latest numbers shown with their age
- [test] backend/tests/test_integrations.py::test_district_uses_real_register_and_never_routes_on_stale_data — synthetic only while empty; stale capacity excluded from 108
- [test] backend/tests/test_integrations.py::test_108_api_requires_a_valid_key — missing, wrong, revoked or wrong-purpose keys refused; use audited
- [test] backend/tests/test_integrations.py::test_ihip_manual_submission_needs_the_portal_acknowledgement — no invented reference in manual mode; upload sheet exported
- [test] backend/tests/test_integrations.py::test_abdm_sandbox_connection_check — mock by default; sandbox session checked without leaking the secret
- [eval] approval/nurse_cannot_manage_facilities — only the CMHO or administrator changes the register
- [eval] approval/cmho_cannot_create_api_keys — API keys are the administrator's
