# Module specs

One half-page spec per module, written **before** asking anyone (human or AI) to build or change it.

Template:

```markdown
# <Module>
Goal: one sentence.
Users: who, on which page.
Inputs: data the agent sees (and what it must not see).
Outputs: shape of the result.
Must: hard rules (link docs/safety.md rule numbers).
Approval: which harness/approval.py action, if any.
Acceptance tests:
- [test] backend/tests/test_x.py::test_name — what it proves
- [eval] agent/case_id — what it proves
```

`backend/tests/test_architecture.py` checks that every `[test]` and `[eval]` reference exists, so the
acceptance tests in a spec are always real.
