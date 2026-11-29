# AI scribe

Goal: Turn a consultation into a draft note and documents that the doctor reviews and signs.

Users: Doctors: `/doctor`.

Inputs: Consent, audio (deleted after transcription) or transcript; the encounter.

Outputs: Note {sections with evidence quotes, medicines with dose/frequency/duration}, warnings, documents.

Must:
- Only what was said; every item has a transcript quote (S1, S2).
- Unclear items are marked and block signing (S7).
- Rules-only draft when no model is available (S12).

Approval: `scribe.sign` (doctor)

Acceptance tests:
- [eval] scribe/llm_grounded_note_accepted — Hinglish fever note includes fever, 3 days, headache
- [eval] scribe/llm_invented_diagnosis_removed — a diagnosis the doctor did not say is removed
- [eval] scribe/llm_invented_medicine_removed — a medicine not in the transcript is removed
- [eval] scribe/no_diagnosis_stated — no diagnosis stated ⇒ empty assessment
- [test] backend/tests/test_scribe.py::test_uploaded_audio_is_transcribed_and_not_stored — audio not stored
- [test] backend/tests/test_scribe.py::test_full_scribe_flow — consent → draft → sign
