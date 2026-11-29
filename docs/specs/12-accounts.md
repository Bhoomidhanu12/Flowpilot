# Accounts and administration

Goal: personal staff accounts with safe passwords, managed by the hospital administrator, so FlowPilot is used like a real hospital system rather than a shared demo login.

Users: administrator (`/admin`); every staff member (sign-in, first-login password change, `/account`).

Inputs: email + password at sign-in; for the administrator: name, email, role of new staff.

Outputs: bearer token (12 h, one shift) and whether a password change is required; one-time temporary passwords shown only to the administrator who created or reset them.

Must:
- Passwords: at least 12 characters, not the email name, not a common password; stored as Argon2 hashes only.
- New and reset accounts get a random temporary password and must change it at first sign-in; until then every API call except `/auth/me` and `/auth/password` is refused (also the live WebSocket).
- 5 wrong passwords lock the account for 15 minutes; the error never says whether the email exists.
- Accounts are deactivated, never deleted (audit history keeps its author). The administrator cannot deactivate themself, and the last active administrator cannot be deactivated.
- Every create, reset, (de)activation, rename and password change is in the audit log (no passwords in it).
- Demo mode (scripted tour) is off unless `DEMO_MODE_ENABLED=true`.
- **Prototype quick sign-in** (`QUICK_SIGNIN_ENABLED=true`, never in production): the sign-in screen shows the
  roles; choosing one signs in directly as that role's first active staff account, without a password. The
  token is marked `via=quick`, every quick sign-in is audited, and email + password sign-in stays available.
  Anyone who can open the app gets every role, so it is for prototypes on a trusted network only.
- **Dummy accounts** (`DUMMY_ACCOUNTS_ENABLED=true`, never in production): one account per role at
  `@dummy.flowpilot.local` with a shared, published password, listed on the sign-in screen. They sign in through
  the normal password check (lockout, audit). Their password cannot be changed or reset (it is published), they are
  refused when the setting is off, and a dummy administrator cannot reset, deactivate or create administrator
  accounts, nor touch real (non-dummy) accounts.

Approval: `user.manage` and `hospital.configure` (administrator only), in `backend/harness/approval.py`.

Acceptance tests:
- [test] backend/tests/test_accounts.py::test_first_login_requires_password_change — temporary password must be changed before using the app
- [test] backend/tests/test_accounts.py::test_lockout_after_failed_attempts — 5 wrong passwords lock the account
- [test] backend/tests/test_accounts.py::test_admin_manages_staff_accounts — create, reset, deactivate, audited, admin only
- [test] backend/tests/test_accounts.py::test_password_policy — weak passwords refused
- [test] backend/tests/test_accounts.py::test_last_admin_cannot_be_deactivated — the hospital never loses its administrator
- [test] backend/tests/test_accounts.py::test_quick_signin_by_role — role picker signs in directly when enabled, audited
- [test] backend/tests/test_accounts.py::test_quick_signin_refused_when_disabled_or_production — off by default, never in production
- [test] backend/tests/test_accounts.py::test_dummy_accounts_sign_in_with_published_password — listed, real password check, audited
- [test] backend/tests/test_accounts.py::test_dummy_accounts_are_contained — off by default, refused in production, password fixed, dummy admin cannot touch real accounts
- [eval] approval/nurse_cannot_manage_users — only the administrator manages accounts
- [eval] approval/ms_cannot_manage_users — not even the medical superintendent
