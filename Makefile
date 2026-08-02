SHELL := /bin/bash
PYTHON := .venv/bin/python
PIP := .venv/bin/pip
PANDOC_VERSION := 3.10.1
PANDOC_DIR := $(CURDIR)/data/tools/pandoc-$(PANDOC_VERSION)/bin
OCR_MEMORY_LIMIT := 1073741824
OCR_SWAP_LIMIT := 268435456
RETRIEVAL_MEMORY_LIMIT := 1610612736
RETRIEVAL_SWAP_LIMIT := 268435456

.PHONY: setup setup-e2e setup-pandoc setup-ocr setup-retrieval migrate migration-check parsing-check job-check retrieval-check model-check workflow-check assistant-check research-check test-ocr dev check test test-e2e clean

setup:
	@test -x $(PYTHON) || python3 -m venv .venv
	$(PIP) install --upgrade pip
	$(PIP) install -e 'apps/api[dev]'
	npm --prefix apps/web ci

setup-e2e:
	npm --prefix apps/web exec -- playwright install chromium

setup-pandoc:
	./scripts/setup-pandoc.sh

setup-ocr:
	@command -v tesseract >/dev/null || { echo "Install Tesseract first; see README.md" >&2; exit 1; }
	@tesseract --list-langs 2>/dev/null | grep -Fxq jpn_vert || \
		{ echo "Install the Tesseract jpn_vert language model; see README.md" >&2; exit 1; }

setup-retrieval:
	$(PYTHON) -c 'from pathlib import Path; from kotonoha_api.retrieval.embeddings import FastEmbedTextEmbedder; FastEmbedTextEmbedder(model_id="sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2", cache_dir=Path("data/models/fastembed"), threads=2, local_files_only=False).embed_query("模型准备")'

migrate:
	$(PYTHON) -m alembic -c apps/api/alembic.ini upgrade head

migration-check:
	$(PYTHON) -m alembic -c apps/api/alembic.ini check

parsing-check:
	PATH="$(PANDOC_DIR):$$PATH" KOTONOHA_REQUIRE_SYSTEM_PARSERS=1 \
		$(PYTHON) -m pytest apps/api/tests -m system_pandoc
	$(MAKE) test-ocr

job-check:
	@systemctl --user is-system-running | grep -Fxq running || \
		{ echo "A running systemd user manager is required for parser cgroups." >&2; exit 1; }
	$(PYTHON) -m pytest apps/api/tests -m system_cgroup

retrieval-check:
	@systemctl --user is-system-running | grep -Fxq running || \
		{ echo "A running systemd user manager is required for retrieval isolation." >&2; exit 1; }
	systemd-run --user --pipe --wait --collect --quiet \
		-p MemoryMax=$(RETRIEVAL_MEMORY_LIMIT) -p MemorySwapMax=$(RETRIEVAL_SWAP_LIMIT) \
		-p TasksMax=64 -p RuntimeMaxSec=240s -p WorkingDirectory=$(CURDIR) \
		-- /usr/bin/env KOTONOHA_REQUIRE_RETRIEVAL=1 \
		HF_HUB_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1 \
		KOTONOHA_RETRIEVAL_REPORT=$(CURDIR)/data/evaluations/stage5-retrieval.json \
		$(abspath $(PYTHON)) -m pytest apps/api/tests -m retrieval_acceptance

model-check:
	$(PYTHON) -m pytest \
		apps/api/tests/test_model_providers.py \
		apps/api/tests/test_model_privacy.py

workflow-check:
	$(PYTHON) -m pytest \
		apps/api/tests/test_workflows.py \
		apps/api/tests/test_migrations.py

assistant-check:
	$(PYTHON) -m pytest \
		apps/api/tests/test_assistant.py \
		apps/api/tests/test_migrations.py

research-check:
	$(PYTHON) -m pytest \
		apps/api/tests/test_research_clients.py \
		apps/api/tests/test_research.py \
		apps/api/tests/test_assistant.py \
		apps/api/tests/test_migrations.py

test-ocr:
	systemd-run --user --pipe --wait --collect --quiet \
		-p MemoryMax=$(OCR_MEMORY_LIMIT) -p MemorySwapMax=$(OCR_SWAP_LIMIT) \
		-p TasksMax=32 -p RuntimeMaxSec=240s -p WorkingDirectory=$(CURDIR) \
		-- /usr/bin/env KOTONOHA_REQUIRE_TESSERACT=1 \
		$(abspath $(PYTHON)) -m pytest apps/api/tests -m ocr_acceptance

dev:
	./scripts/dev.sh

check:
	$(PYTHON) -m ruff check apps/api
	$(PYTHON) -m ruff format --check apps/api
	$(PYTHON) -m mypy apps/api/src apps/api/tests
	$(PYTHON) -m pytest apps/api/tests -m 'not system_pandoc and not ocr_acceptance and not system_cgroup and not retrieval_acceptance'
	npm --prefix apps/web run lint
	npm --prefix apps/web run typecheck
	npm --prefix apps/web run test
	npm --prefix apps/web run build

test:
	$(PYTHON) -m pytest apps/api/tests -m 'not system_pandoc and not ocr_acceptance and not system_cgroup and not retrieval_acceptance'
	npm --prefix apps/web run test

test-e2e:
	npm --prefix apps/web run test:e2e

clean:
	find apps -type d -name __pycache__ -prune -exec rm -rf {} +
	find apps -type d -name .pytest_cache -prune -exec rm -rf {} +
	rm -rf apps/web/dist apps/web/playwright-report apps/web/test-results
