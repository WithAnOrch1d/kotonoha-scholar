SHELL := /bin/bash
PYTHON := .venv/bin/python
PIP := .venv/bin/pip

.PHONY: setup setup-e2e migrate migration-check dev check test test-e2e clean

setup:
	@test -x $(PYTHON) || python3 -m venv .venv
	$(PIP) install --upgrade pip
	$(PIP) install -e 'apps/api[dev]'
	npm --prefix apps/web ci

setup-e2e:
	npm --prefix apps/web exec -- playwright install chromium

migrate:
	$(PYTHON) -m alembic -c apps/api/alembic.ini upgrade head

migration-check:
	$(PYTHON) -m alembic -c apps/api/alembic.ini check

dev:
	./scripts/dev.sh

check:
	$(PYTHON) -m ruff check apps/api
	$(PYTHON) -m ruff format --check apps/api
	$(PYTHON) -m mypy apps/api/src apps/api/tests
	$(PYTHON) -m pytest apps/api/tests
	npm --prefix apps/web run lint
	npm --prefix apps/web run typecheck
	npm --prefix apps/web run test
	npm --prefix apps/web run build

test:
	$(PYTHON) -m pytest apps/api/tests
	npm --prefix apps/web run test

test-e2e:
	npm --prefix apps/web run test:e2e

clean:
	find apps -type d -name __pycache__ -prune -exec rm -rf {} +
	find apps -type d -name .pytest_cache -prune -exec rm -rf {} +
	rm -rf apps/web/dist apps/web/playwright-report apps/web/test-results
