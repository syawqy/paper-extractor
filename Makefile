PY := .venv/bin/python

.PHONY: venv up down test check run logs clean e2e

## Create (or refresh) the local virtualenv with dev dependencies.
venv:
	@test -d .venv || python3 -m venv .venv
	$(PY) -m pip install --quiet --upgrade pip
	$(PY) -m pip install --quiet -e ".[dev]"

## Start web + worker + redis with Docker Compose.
up:
	docker compose up --build -d

## Stop the Docker Compose stack.
down:
	docker compose down

## Run the full pytest suite (unit + integration).
test: venv
	$(PY) -m pytest

## Lint + format check (ruff) and type check (mypy strict).
check: venv
	$(PY) -m ruff check .
	$(PY) -m ruff format --check .
	$(PY) -m mypy

## Run the web app locally (needs a reachable redis at $REDIS_URL).
run: venv
	$(PY) -m uvicorn app.main:create_app --factory --host 0.0.0.0 --port 8824

## Tail Docker Compose logs.
logs:
	docker compose logs -f

clean:
	rm -rf .venv .pytest_cache .mypy_cache .ruff_cache data .coverage
	find . -type d -name __pycache__ -exec rm -rf {} +
## End-to-end flow against the deployed web app (public URL).
e2e: venv
	E2E_BASE_URL=$${E2E_BASE_URL:-https://papers.syawqy.my.id} $(PY) -m pytest tests/test_e2e.py -v
