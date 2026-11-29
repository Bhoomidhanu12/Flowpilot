# Data model

Generated from `backend/models` by `python tools/gen_data_model.py`. Do not edit by hand:
`backend/tests/test_architecture.py` fails if this file is out of date.

All data is synthetic. Datetimes are stored in UTC (SQLite drops the timezone; read with `as_utc`).
New columns on existing tables need a migration plan: `create_all` only creates missing tables.

## Hospital and people

### `hospitals`

| column | type | notes |
| --- | --- | --- |
| `id` | integer | PK |
| `name` | varchar(200) | required, indexed |
| `district` | varchar(100) | required |
| `state` | varchar(100) | required |
| `facility_code` | varchar(80) | unique |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

### `wards`

| column | type | notes |
| --- | --- | --- |
| `id` | integer | PK |
| `hospital_id` | integer | → `hospitals.id`, required, indexed |
| `name` | varchar(120) | required |
| `ward_type` | varchar(60) | required |
| `floor` | varchar(40) |  |
| `is_active` | boolean | required |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

### `ward_rules`

| column | type | notes |
| --- | --- | --- |
| `ward_id` | integer | PK, → `wards.id` |
| `sex_restriction` | varchar(10) |  |
| `min_age` | integer |  |
| `max_age` | integer |  |
| `max_patients_per_nurse_day` | double | required |
| `max_patients_per_nurse_night` | double | required |
| `overflow_ward_ids` | json | required |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

Checks: `sex_restriction IN ('male', 'female') OR sex_restriction IS NULL`

### `beds`

| column | type | notes |
| --- | --- | --- |
| `id` | integer | PK |
| `ward_id` | integer | → `wards.id`, required, indexed |
| `bed_number` | varchar(40) | required |
| `status` | varchar(20) | required, indexed |
| `current_patient_id` | integer | → `patients.id` |
| `expected_free_at` | datetime |  |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

Checks: `status IN ('free', 'occupied', 'cleaning', 'reserved', 'blocked', 'freeing')`

### `bed_capabilities`

| column | type | notes |
| --- | --- | --- |
| `bed_id` | integer | PK, → `beds.id` |
| `isolation` | boolean | required |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

### `users`

| column | type | notes |
| --- | --- | --- |
| `id` | integer | PK |
| `email` | varchar(320) | required, unique |
| `full_name` | varchar(160) | required |
| `password_hash` | varchar(255) | required |
| `role` | varchar(40) | required, indexed |
| `is_active` | boolean | required |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

Checks: `role IN ('patient', 'doctor', 'nurse', 'bed_manager', 'medical_superintendent', 'cmho', 'admin')`

### `user_security`

| column | type | notes |
| --- | --- | --- |
| `user_id` | integer | PK, → `users.id` |
| `must_change_password` | boolean | required |
| `password_changed_at` | datetime |  |
| `failed_attempts` | integer | required |
| `locked_until` | datetime |  |
| `last_login_at` | datetime |  |
| `created_by_user_id` | integer | → `users.id` |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

### `staff`

| column | type | notes |
| --- | --- | --- |
| `id` | integer | PK |
| `hospital_id` | integer | → `hospitals.id`, required, indexed |
| `user_id` | integer | → `users.id` |
| `full_name` | varchar(160) | required |
| `role` | varchar(60) | required, indexed |
| `department` | varchar(100) |  |
| `is_active` | boolean | required |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

### `shifts`

| column | type | notes |
| --- | --- | --- |
| `id` | integer | PK |
| `staff_id` | integer | → `staff.id`, required, indexed |
| `ward_id` | integer | → `wards.id` |
| `starts_at` | datetime | required |
| `ends_at` | datetime | required |
| `status` | varchar(30) | required |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

### `patients`

| column | type | notes |
| --- | --- | --- |
| `id` | integer | PK |
| `hospital_id` | integer | → `hospitals.id`, required, indexed |
| `abha_id` | varchar(80) | unique |
| `full_name` | varchar(160) | required |
| `date_of_birth` | varchar(10) |  |
| `sex` | varchar(30) |  |
| `phone` | varchar(30) |  |
| `address` | text |  |
| `is_synthetic` | boolean | required |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

### `patient_precautions`

| column | type | notes |
| --- | --- | --- |
| `id` | integer | PK |
| `patient_id` | integer | → `patients.id`, required, indexed |
| `encounter_id` | integer | → `encounters.id` |
| `precaution` | varchar(20) | required |
| `set_by_role` | varchar(20) | required |
| `active` | boolean | required |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

Checks: `precaution IN ('airborne', 'droplet', 'contact')`; `set_by_role IN ('nurse', 'doctor')`

## Patient flow

### `encounters`

| column | type | notes |
| --- | --- | --- |
| `id` | integer | PK |
| `patient_id` | integer | → `patients.id`, required, indexed |
| `hospital_id` | integer | → `hospitals.id`, required, indexed |
| `type` | varchar(10) | required, indexed |
| `ward_id` | integer | → `wards.id` |
| `bed_id` | integer | → `beds.id` |
| `status` | varchar(30) | required, indexed |
| `started_at` | datetime | required |
| `ended_at` | datetime |  |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

Checks: `type IN ('opd', 'ed', 'ipd')`

### `triage_assessments`

| column | type | notes |
| --- | --- | --- |
| `id` | integer | PK |
| `encounter_id` | integer | → `encounters.id`, required, indexed |
| `level` | integer | required |
| `assessed_by_role` | varchar(30) | required |
| `assessed_by_user_id` | integer | → `users.id` |
| `assessed_at` | datetime | required |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

Checks: `assessed_by_role = 'nurse'`; `level BETWEEN 1 AND 5`

### `bed_requests`

| column | type | notes |
| --- | --- | --- |
| `id` | integer | PK |
| `hospital_id` | integer | → `hospitals.id`, required, indexed |
| `patient_id` | integer | → `patients.id`, required, indexed |
| `encounter_id` | integer | → `encounters.id`, indexed |
| `requested_ward_id` | integer | → `wards.id`, required |
| `source` | varchar(10) | required |
| `status` | varchar(20) | required, indexed |
| `requested_at` | datetime | required |
| `assigned_bed_id` | integer | → `beds.id` |
| `assigned_at` | datetime |  |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

Checks: `source IN ('ed', 'opd')`; `status IN ('waiting', 'assigned', 'admitted', 'cancelled')`

### `tasks`

| column | type | notes |
| --- | --- | --- |
| `id` | integer | PK |
| `hospital_id` | integer | → `hospitals.id`, required, indexed |
| `encounter_id` | integer | → `encounters.id` |
| `bed_id` | integer | → `beds.id` |
| `assigned_staff_id` | integer | → `staff.id` |
| `type` | varchar(30) | required, indexed |
| `status` | varchar(30) | required, indexed |
| `description` | text | required |
| `due_at` | datetime |  |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

Checks: `type IN ('cleaning', 'transport', 'pharmacy', 'billing')`

### `discharge_checklists`

| column | type | notes |
| --- | --- | --- |
| `id` | integer | PK |
| `encounter_id` | integer | → `encounters.id`, required, indexed |
| `items` | json | required |
| `status` | varchar(30) | required |
| `created_by_agent` | varchar(80) | required |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

## Planning and approvals

### `plans`

| column | type | notes |
| --- | --- | --- |
| `id` | integer | PK |
| `hospital_id` | integer | → `hospitals.id`, required, indexed |
| `created_by_agent` | varchar(80) | required |
| `recommendation` | text | required |
| `reasons` | json | required |
| `alternatives` | json | required |
| `status` | varchar(20) | required, indexed |
| `approved_by_user_id` | integer | → `users.id` |
| `decision_at` | datetime |  |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

Checks: `status IN ('proposed', 'approved', 'rejected', 'executed')`

### `plan_details`

| column | type | notes |
| --- | --- | --- |
| `plan_id` | integer | PK, → `plans.id` |
| `hospital_id` | integer | → `hospitals.id`, required, indexed |
| `scenario` | json | required |
| `snapshot` | json | required |
| `options` | json | required |
| `recommended_option` | varchar(20) | required |
| `explanations` | json | required |
| `approved_option` | varchar(20) |  |
| `edited` | boolean | required |
| `decision_note` | text |  |
| `execution` | json |  |
| `proposed_by_user_id` | integer | → `users.id` |
| `as_of` | datetime | required |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

### `notifications`

| column | type | notes |
| --- | --- | --- |
| `id` | integer | PK |
| `hospital_id` | integer | → `hospitals.id`, required, indexed |
| `recipient_role` | varchar(40) | required, indexed |
| `ward_id` | integer | → `wards.id` |
| `plan_id` | integer | → `plans.id`, indexed |
| `title` | varchar(200) | required |
| `body` | text | required |
| `read_at` | datetime |  |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

## Clinical documentation

### `scribe_sessions`

| column | type | notes |
| --- | --- | --- |
| `id` | integer | PK |
| `doctor_user_id` | integer | → `users.id`, required, indexed |
| `encounter_id` | integer | → `encounters.id`, indexed |
| `status` | varchar(20) | required, indexed |
| `consent_given` | boolean | required |
| `consent_text` | text | required |
| `consent_at` | datetime | required |
| `language_hint` | varchar(20) | required |
| `sample_id` | varchar(60) |  |
| `started_at` | datetime | required |
| `audio_seconds` | double |  |
| `transcript` | text |  |
| `transcript_source` | varchar(40) |  |
| `detected_language` | varchar(20) |  |
| `ai_note` | json |  |
| `note` | json |  |
| `note_source` | varchar(30) |  |
| `warnings` | json | required |
| `documents` | json | required |
| `signed_at` | datetime |  |
| `signed_note_id` | integer | → `clinical_notes.id` |
| `start_to_sign_seconds` | double |  |
| `edits_count` | integer | required |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

Checks: `consent_given = 1`; `status IN ('started', 'transcribed', 'drafted', 'signed', 'discarded')`

### `clinical_notes`

| column | type | notes |
| --- | --- | --- |
| `id` | integer | PK |
| `encounter_id` | integer | → `encounters.id`, required, indexed |
| `author_user_id` | integer | → `users.id` |
| `note_type` | varchar(50) | required |
| `content` | text | required |
| `source` | varchar(30) | required |
| `approval_status` | varchar(30) | required |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

### `medication_orders`

| column | type | notes |
| --- | --- | --- |
| `id` | integer | PK |
| `encounter_id` | integer | → `encounters.id`, required, indexed |
| `drug` | varchar(120) | required |
| `dose` | varchar(60) | required |
| `route` | varchar(20) | required |
| `frequency` | varchar(20) | required |
| `schedule_times` | json | required |
| `status` | varchar(20) | required |
| `started_at` | datetime | required |
| `ordered_by_user_id` | integer | → `users.id` |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

Checks: `status IN ('active', 'stopped')`

## Smart OPD

### `opd_chats`

| column | type | notes |
| --- | --- | --- |
| `id` | integer | PK |
| `channel` | varchar(20) | required |
| `chat_key` | varchar(80) | required, unique |
| `hospital_id` | integer | → `hospitals.id`, required, indexed |
| `language` | varchar(5) |  |
| `state` | varchar(30) | required |
| `data` | json | required |
| `registration_id` | integer | → `opd_registrations.id` |
| `last_message_at` | datetime |  |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

Checks: `channel IN ('web', 'whatsapp')`

### `opd_chat_messages`

| column | type | notes |
| --- | --- | --- |
| `id` | integer | PK |
| `chat_id` | integer | → `opd_chats.id`, required, indexed |
| `direction` | varchar(5) | required |
| `text` | text | required |
| `kind` | varchar(20) | required |
| `options` | json |  |
| `payload` | json |  |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

Checks: `direction IN ('in', 'out')`

### `opd_registrations`

| column | type | notes |
| --- | --- | --- |
| `id` | integer | PK |
| `hospital_id` | integer | → `hospitals.id`, required, indexed |
| `chat_id` | integer | → `opd_chats.id` |
| `patient_id` | integer | → `patients.id`, indexed |
| `encounter_id` | integer | → `encounters.id`, indexed |
| `token_id` | integer | → `opd_tokens.id`, indexed |
| `status` | varchar(30) | required |
| `language` | varchar(5) | required |
| `symptoms` | text | required |
| `suggested_department` | varchar(20) |  |
| `suggestion_reasons` | json | required |
| `department` | varchar(20) |  |
| `department_set_by` | varchar(30) | required |
| `overridden_by_user_id` | integer | → `users.id` |
| `red_flags` | json | required |
| `abha_status` | varchar(20) | required |
| `channel` | varchar(20) | required |
| `registered_at` | datetime | required |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

Checks: `status IN ('registered', 'emergency_redirect')`

### `opd_tokens`

| column | type | notes |
| --- | --- | --- |
| `id` | integer | PK |
| `encounter_id` | integer | → `encounters.id`, required, unique |
| `token_number` | varchar(30) | required, indexed |
| `department` | varchar(100) | required |
| `status` | varchar(30) | required, indexed |
| `issued_at` | datetime | required |
| `called_at` | datetime |  |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

## Ward care

### `vitals`

| column | type | notes |
| --- | --- | --- |
| `id` | integer | PK |
| `encounter_id` | integer | → `encounters.id`, required, indexed |
| `recorded_by_user_id` | integer | → `users.id` |
| `observed_at` | datetime | required |
| `measurements` | json | required |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

### `medication_administrations`

| column | type | notes |
| --- | --- | --- |
| `id` | integer | PK |
| `order_id` | integer | → `medication_orders.id`, required, indexed |
| `encounter_id` | integer | → `encounters.id`, required, indexed |
| `scheduled_at` | datetime | required, indexed |
| `status` | varchar(20) | required |
| `given_at` | datetime |  |
| `given_by_user_id` | integer | → `users.id` |
| `note` | text |  |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

Checks: `status IN ('due', 'given', 'missed', 'held')`

### `lab_orders`

| column | type | notes |
| --- | --- | --- |
| `id` | integer | PK |
| `encounter_id` | integer | → `encounters.id`, required, indexed |
| `test` | varchar(120) | required |
| `status` | varchar(20) | required |
| `ordered_at` | datetime | required |
| `resulted_at` | datetime |  |
| `result_text` | text |  |
| `abnormal` | boolean | required |
| `acknowledged` | boolean | required |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

Checks: `status IN ('ordered', 'sample_collected', 'resulted')`

### `nursing_risk_assessments`

| column | type | notes |
| --- | --- | --- |
| `id` | integer | PK |
| `encounter_id` | integer | → `encounters.id`, required, indexed |
| `morse_fall_score` | integer |  |
| `braden_score` | integer |  |
| `assessed_at` | datetime | required |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

### `handovers`

| column | type | notes |
| --- | --- | --- |
| `id` | integer | PK |
| `hospital_id` | integer | → `hospitals.id`, required, indexed |
| `ward_id` | integer | → `wards.id`, required, indexed |
| `shift_from` | varchar(20) | required |
| `shift_to` | varchar(20) | required |
| `shift_end_at` | datetime | required |
| `status` | varchar(20) | required, indexed |
| `outgoing_user_id` | integer | → `users.id`, required |
| `incoming_user_id` | integer | → `users.id` |
| `generated_at` | datetime | required |
| `confirmed_at` | datetime |  |
| `acknowledged_at` | datetime |  |
| `items` | json | required |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

Checks: `status IN ('draft', 'confirmed', 'acknowledged')`

## Reports and evaluation

### `reports`

| column | type | notes |
| --- | --- | --- |
| `id` | integer | PK |
| `hospital_id` | integer | → `hospitals.id`, required, indexed |
| `report_type` | varchar(80) | required, indexed |
| `period_start` | datetime | required |
| `period_end` | datetime | required |
| `content` | json | required |
| `generated_by_user_id` | integer | → `users.id` |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

### `report_reviews`

| column | type | notes |
| --- | --- | --- |
| `report_id` | integer | PK, → `reports.id` |
| `status` | varchar(20) | required, indexed |
| `trigger` | varchar(20) | required |
| `reviewed_by_user_id` | integer | → `users.id` |
| `reviewed_at` | datetime |  |
| `submitted_by_user_id` | integer | → `users.id` |
| `submitted_at` | datetime |  |
| `submission_ref` | varchar(60) |  |
| `review_note` | text |  |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

Checks: `status IN ('draft', 'reviewed', 'submitted')`

### `incidents`

| column | type | notes |
| --- | --- | --- |
| `id` | integer | PK |
| `hospital_id` | integer | → `hospitals.id`, required, indexed |
| `reported_by_user_id` | integer | → `users.id`, required |
| `reported_at` | datetime | required, indexed |
| `transcript` | text | required |
| `transcript_source` | varchar(30) | required |
| `structured` | json | required |
| `structuring_source` | varchar(20) | required |
| `category` | varchar(40) | required, indexed |
| `severity` | varchar(20) | required, indexed |
| `status` | varchar(20) | required |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

Checks: `status IN ('open', 'reviewed', 'closed')`

### `evaluations`

| column | type | notes |
| --- | --- | --- |
| `id` | integer | PK |
| `days` | double | required |
| `seed` | integer | required |
| `dengue_surge` | boolean | required |
| `results` | json | required |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

## District and integrations

### `facilities`

| column | type | notes |
| --- | --- | --- |
| `id` | integer | PK |
| `code` | varchar(40) | required, unique |
| `name` | varchar(160) | required |
| `kind` | varchar(80) | required |
| `block` | varchar(80) |  |
| `lat` | float | required |
| `lon` | float | required |
| `hfr_id` | varchar(40) |  |
| `beds_total` | integer | required |
| `icu_total` | integer | required |
| `ed_capacity` | integer | required |
| `active` | boolean | required |
| `update_token_hash` | varchar(64) | indexed |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

### `facility_status`

| column | type | notes |
| --- | --- | --- |
| `id` | integer | PK |
| `facility_id` | integer | → `facilities.id`, required, indexed |
| `reported_at` | datetime | required, indexed |
| `beds_free` | integer | required |
| `icu_free` | integer | required |
| `ed_waiting` | integer | required |
| `fever_cases` | integer |  |
| `dengue_cases` | integer |  |
| `diarrhoea_cases` | integer |  |
| `source` | varchar(20) | required |
| `reported_by` | varchar(120) |  |

### `api_keys`

| column | type | notes |
| --- | --- | --- |
| `id` | integer | PK |
| `name` | varchar(120) | required |
| `purpose` | varchar(30) | required, indexed |
| `prefix` | varchar(12) | required |
| `key_hash` | varchar(64) | required, unique |
| `created_by_user_id` | integer | → `users.id` |
| `last_used_at` | datetime |  |
| `revoked_at` | datetime |  |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

## Events, audit and harness

### `events`

| column | type | notes |
| --- | --- | --- |
| `id` | integer | PK |
| `event_type` | varchar(120) | required, indexed |
| `payload` | json | required |
| `source` | varchar(80) | required |
| `correlation_id` | varchar(80) | indexed |
| `published_at` | datetime | required |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

### `audit_log`

| column | type | notes |
| --- | --- | --- |
| `id` | integer | PK |
| `actor_user_id` | integer | → `users.id`, indexed |
| `actor_type` | varchar(30) | required, indexed |
| `action` | varchar(120) | required, indexed |
| `entity_type` | varchar(80) | required, indexed |
| `entity_id` | varchar(80) | indexed |
| `details` | json | required |
| `correlation_id` | varchar(80) | indexed |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

### `agent_traces`

| column | type | notes |
| --- | --- | --- |
| `id` | integer | PK |
| `trace_id` | varchar(32) | required, unique |
| `parent_trace_id` | varchar(32) | indexed |
| `agent` | varchar(60) | required, indexed |
| `user_id` | integer | → `users.id` |
| `scope` | varchar(80) |  |
| `started_at` | datetime | required, indexed |
| `latency_ms` | float | required |
| `status` | varchar(20) | required, indexed |
| `source` | varchar(20) | required |
| `model` | varchar(80) |  |
| `llm_calls` | integer | required |
| `tool_calls` | integer | required |
| `guard_events` | integer | required |
| `input_summary` | text | required |
| `output_summary` | text | required |
| `steps` | json | required |
| `error` | text |  |

### `sim_runs`

| column | type | notes |
| --- | --- | --- |
| `id` | integer | PK |
| `run_id` | varchar(40) | required, unique |
| `hospital_id` | integer | → `hospitals.id`, required, indexed |
| `policy` | varchar(20) | required, indexed |
| `status` | varchar(20) | required, indexed |
| `seed` | integer | required |
| `config` | json | required |
| `sim_start` | datetime | required |
| `sim_end` | datetime | required |
| `metrics` | json |  |
| `finished_at` | datetime |  |
| `created_at` | datetime | required |
| `updated_at` | datetime | required |

Checks: `policy IN ('baseline', 'flowpilot')`; `status IN ('running', 'completed', 'interrupted', 'failed')`
