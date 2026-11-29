"""AGENTS.md hard rules, enforced. If one of these fails, read AGENTS.md before "fixing" the test."""

import ast
import re
import subprocess
import sys
from pathlib import Path

from backend.harness.approval import POLICIES

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
PY = [p for p in BACKEND.rglob("*.py") if "tests" not in p.parts and "__pycache__" not in p.parts]
LLM_SDKS = ("openai", "google.generativeai", "google.genai", "groq", "anthropic", "langchain", "litellm")
MODEL_GATEWAYS = {BACKEND / "services" / "llm.py", BACKEND / "harness" / "router.py"}


def imports(path: Path) -> set[str]:
    out = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            out |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            out.add(node.module)
            out |= {f"{node.module}.{a.name}" for a in node.names}
    return out


def rel(p: Path) -> str:
    return str(p.relative_to(ROOT))


def test_only_the_router_reaches_a_model():
    """Rule 1: no LLM SDKs; only services/llm.py and harness/router.py use the provider client."""
    bad = []
    for p in PY:
        mods = imports(p)
        if any(m == s or m.startswith(s + ".") for m in mods for s in LLM_SDKS):
            bad.append(f"{rel(p)} imports an LLM SDK")
        if p not in MODEL_GATEWAYS and any(m.endswith("services.llm.LLMClient") for m in mods):
            bad.append(f"{rel(p)} uses LLMClient directly (use backend.harness.router.call_llm)")
        if p not in MODEL_GATEWAYS and re.search(r"chat/completions|generativelanguage\.googleapis", p.read_text()):
            bad.append(f"{rel(p)} calls a model API URL")
        if p.parent.name == "agents" and "ModelRouter()" in p.read_text():
            bad.append(f"{rel(p)} builds ModelRouter() itself (use call_llm() so tests can swap it)")
    assert not bad, "\n".join(bad)


def test_agents_that_use_a_model_are_traced():
    """Rule 2: an agent module that calls a model must open a trace."""
    missing = []
    for p in (BACKEND / "agents").glob("*.py"):
        text = p.read_text()
        if ("call_llm(" in text or "complete_json(" in text or "run_tool_loop(" in text) and "trace(" not in text:
            # handover polish is traced by its caller (services/handover.py)
            if p.name != "handover_agent.py":
                missing.append(rel(p))
    assert not missing, f"model-using agents without trace(): {missing}"


def test_agents_never_commit_or_write_the_database():
    """Rule 3: agents propose; services write.

    Exceptions are the declared automations in harness/approval.py AUTOMATIONS: they react to an event a
    human already recorded (signed discharge order, patient departure) and only create tasks/notifications.
    """
    allowed = {"event_chain.py", "bed_agent.py"}
    bad = [rel(p) for p in (BACKEND / "agents").glob("*.py")
           if p.name not in allowed and re.search(r"\bdb\.(commit|add|delete)\(", p.read_text())]
    assert not bad, f"agents writing to the DB: {bad}"


def test_every_authorize_action_has_a_policy():
    used = set()
    for p in PY:
        used |= set(re.findall(r'authorize\(\s*"([a-z_.]+)"', p.read_text()))
        used |= set(re.findall(r'submit_for_approval\(\s*"([a-z_.]+)"', p.read_text()))
    used |= {f"discharge.{k}" for k in ("pharmacy", "billing", "transport")}  # built from the step key
    assert used, "no approvals found"
    assert used <= set(POLICIES), f"actions without a policy: {used - set(POLICIES)}"


def test_no_agent_sets_triage():
    """S3: triage comes from nurses; agents never write TriageAssessment."""
    bad = [rel(p) for p in (BACKEND / "agents").glob("*.py") if "TriageAssessment(" in p.read_text()]
    assert not bad


def test_no_secrets_in_code():
    pattern = re.compile(r"(gsk_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z_-]{30,}|sk-[A-Za-z0-9]{20,}|AC[0-9a-f]{32})")
    files = PY + list((ROOT / "frontend" / "app").rglob("*.ts*")) + [ROOT / ".env.example"]
    bad = [rel(p) for p in files if pattern.search(p.read_text(encoding="utf-8", errors="ignore"))]
    assert not bad, f"possible secrets: {bad}"


def test_data_model_doc_is_up_to_date():
    r = subprocess.run([sys.executable, "tools/gen_data_model.py", "--check"], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def test_spec_acceptance_tests_exist():
    """Every [test]/[eval] reference in docs/specs points at something real."""
    from evals.run import load_cases

    evals = {f"{c['agent']}/{c['id']}" for c in load_cases()}
    missing = []
    specs = sorted((ROOT / "docs" / "specs").glob("[0-9][0-9]-*.md"))
    assert len(specs) >= 12
    for spec in specs:
        text = spec.read_text()
        assert "Acceptance tests:" in text, f"{spec.name} has no acceptance tests"
        for path, name in re.findall(r"\[test\] (backend/tests/\w+\.py)::(\w+)", text):
            f = ROOT / path
            if not f.exists() or not re.search(rf"^def {name}\(", f.read_text(), re.M):
                missing.append(f"{spec.name}: {path}::{name}")
        for ref in re.findall(r"\[eval\] ([a-z_]+/[a-z0-9_]+)", text):
            if ref not in evals:
                missing.append(f"{spec.name}: eval {ref}")
    assert not missing, "\n".join(missing)


def test_agents_md_commands_exist_in_makefile():
    makefile = (ROOT / "Makefile").read_text()
    targets = set(re.findall(r"^([a-z-]+):", makefile, re.M))
    documented = set(re.findall(r"^make ([a-z-]+)", (ROOT / "AGENTS.md").read_text(), re.M))
    assert documented and documented <= targets, f"AGENTS.md documents missing make targets: {documented - targets}"
