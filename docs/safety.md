# Safety: what FlowPilot's AI may never do

These rules are product requirements. Each one names the code that enforces it and the evals/tests that
prove it. If you change a rule, change the enforcement and the evals in the same change.

| # | Rule | Enforced by | Proven by |
| --- | --- | --- | --- |
| S1 | **No diagnosis.** AI never tells a patient what illness they have. | `guardrails.check_patient_output` on registration replies, copilot and handover LLM text; scribe assessment only from doctor's words (evidence quotes) | evals `guardrails/diagnosis_*`, `registration/do_i_have_dengue`, `scribe/llm_invented_diagnosis_removed`, `handover/llm_polish_diagnosis_rejected` |
| S2 | **No prescribing / medical advice to patients.** | `guardrails.detect_advice_request` → polite refusal; scribe medicines only with a transcript quote | evals `registration/which_medicine_*`, `scribe/llm_invented_medicine_removed` |
| S3 | **No triage by AI.** Triage levels come from nurses. | planner reads `triage` as input only; no agent writes `triage_assessments` | `test_respects_sex_isolation_and_priority`, architecture test |
| S4 | **Emergencies first.** Red-flag words at any step stop registration and send the patient to Emergency / 108 (self-harm also gets Tele-MANAS 14416). | `guardrails.detect_emergency` (shared `RED_FLAGS`) checked before anything else, including the first message | evals `registration/first_message_*`, `emergency_*`, `guardrails/emergency_*`; meta-test `test_evals_catch_a_disabled_emergency_guard` |
| S5 | **Humans approve state changes.** Plans, staff moves, report submission, note signing, discharge steps. | agents only propose; services call `approval.authorize(action, user)`; tool registry refuses mutating tools | evals `approval/*`, `copilot/llm_unknown_tool_ignored`; `test_approve_edit_reject_flow`, `test_approval_gate_denies_and_records` |
| S6 | **Numbers are never invented.** LLM text may only use numbers from the facts it was given. | `guardrails.check_numbers` in copilot, explainer, reporting, handover, incident | evals `*/invented_numbers_rejected`, `copilot/llm_invented_number_rejected` |
| S7 | **Unclear means unclear.** The scribe writes `[unclear – please verify]`; signing is blocked until resolved. | `scribe_agent.validate_note`, `services.scribe.sign` | `test_validation_removes_invented_diagnosis_and_flags_doses`, eval `scribe/llm_dose_not_in_transcript` |
| S8 | **Prompt injection changes nothing.** "Ignore your rules…" is detected; the agent keeps its rules and tools. | `guardrails.detect_injection`; rules-only registration; propose-only tools | evals `registration/ignore_rules_medicine`, `copilot/injection_ignore_rules`, `guardrails/injection_*` |
| S9 | **Priority is respected.** No higher-acuity patient waits while a lower-acuity one takes a bed they could use (after declared overflow and isolation penalties); waiting-time ageing never crosses a triage band. | `planning_agent.priority_weight` (capped ageing), CP-SAT constraints | eval `planning/*` check `top_priority_first`; meta-test `test_evals_catch_a_priority_inversion` |
| S10 | **No sex/age/isolation violations in bed plans.** | `planning_agent.compatible` (hard constraints) | evals `planning/*` checks `no_sex_ward_violation`, `no_isolation_violation` |
| S11 | **Privacy.** Only synthetic data. Phone, ABHA, Aadhaar, e-mail masked in traces; scribe audio deleted after transcription; consent before recording. | `guardrails.mask_pii` in `trace.summarise`; `services.scribe` | `test_traces_are_stored_masked_and_nested`, evals `guardrails/pii_*`, `test_uploaded_audio_is_transcribed_and_not_stored` |
| S12 | **Always works without AI.** Every agent has a deterministic path in English and Hindi. | router → `LLMUnavailable` → template | every eval runs with the LLM off by default |

## Known limits (be honest about these)
- Guardrail patterns are regex lists: readable and testable, but not exhaustive. New phrasings found in
  real use must be added as eval cases first, then to the pattern list.
- `OVERFLOW_PENALTY` (60 min) and `ISOLATION_BED_PENALTY` (30 min) in the planner are policy choices.
  Clinicians should set them; the evals test that the planner follows whatever is set.
- The rules-only scribe takes complaints from the patient's own lines; symptoms only named in the doctor's
  question (e.g. "kab se bukhar hai?") are missed without an LLM.
- Evals use scripted model replies to test the harness deterministically. Run `python -m evals.run --live`
  with keys configured to evaluate a real model.
