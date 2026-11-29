# FlowPilot developer commands. `make check` is the gate for every change (humans and AI tools).
PY ?= $(shell [ -x .venv/bin/python ] && echo .venv/bin/python || echo python3)
NPM ?= npm

.PHONY: app app-stop setup dev backend frontend check lint types test evals docs-check frontend-check sim seed data-model mypy-baseline fmt clean

app:
	./flowpilot.sh start

app-stop:
	./flowpilot.sh stop

setup:
	[ -d .venv ] || python3.11 -m venv .venv
	.venv/bin/pip install -r requirements-dev.txt
	cd frontend && $(NPM) install
	[ -f .env ] || cp .env.example .env
	-.venv/bin/pre-commit install

dev:
	@echo "backend http://localhost:8000/docs · frontend http://localhost:3000"
	$(MAKE) -j2 backend frontend

backend:
	$(PY) -m uvicorn backend.api.main:app --reload --port 8000

frontend:
	cd frontend && $(NPM) run dev

check: lint types test evals docs-check frontend-check
	@echo "make check: all passed"

lint:
	$(PY) -m ruff check backend evals tools

types:
	$(PY) tools/mypy_ratchet.py

test:
	LLM_MODE=off $(PY) -m pytest -q

evals:
	LLM_MODE=off $(PY) -m evals.run

docs-check:
	$(PY) tools/gen_data_model.py --check

frontend-check:
	cd frontend && npx tsc --noEmit && npx next lint

sim:
	cd backend && ../$(PY) -m sim.run --policy both --days 7 --speed 0

seed:
	$(PY) -m backend.scripts.seed_demo

data-model:
	$(PY) tools/gen_data_model.py

mypy-baseline:
	$(PY) tools/mypy_ratchet.py --update

fmt:
	$(PY) -m ruff check backend evals tools --fix

clean:
	find . -name __pycache__ -prune -exec rm -rf {} + ; rm -rf .mypy_cache .ruff_cache .pytest_cache
