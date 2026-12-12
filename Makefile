# FlatSplit SaaS. Local dev on any machine with uv; deploy with docker compose on the VM (DEPLOY.md).
PY      ?= .venv/bin/python
PORT    ?= 8790
DATA    ?= $(CURDIR)/data-dev
MODEL_URL ?= https://huggingface.co/Qwen/Qwen2.5-3B-Instruct-GGUF/resolve/main/qwen2.5-3b-instruct-q4_k_m.gguf


.PHONY: eval eval-baseline check
.PHONY: venv lock test compile dev worker build up up-llm down logs setup-token model backup restore-drill

venv:
	uv venv .venv --python 3.12
	VIRTUAL_ENV=.venv uv pip sync requirements.lock.txt

lock:  ## re-pin runtime deps after editing requirements.in
	VIRTUAL_ENV=.venv uv pip install -r requirements.in
	VIRTUAL_ENV=.venv uv pip freeze > requirements.lock.txt

test:
	$(PY) -m pytest -q

eval:  ## golden extraction eval (tests/golden): per-field precision/recall, fails on regression vs baseline
	$(PY) -m tests.golden.run

check: test eval  ## CI gate: test suite + golden eval regression gate

eval-baseline:  ## accept the current eval numbers as the new baseline (after adding cases or a fix)
	$(PY) -m tests.golden.run --update-baseline

compile:
	$(PY) -m py_compile app/*.py

dev:  ## web on http://127.0.0.1:$(PORT) with a throwaway data dir; first run: open it on localhost and set the owner PIN
	FLATSPLIT_MODE=single FLATSPLIT_DATA=$(DATA) FLATSPLIT_PUBLIC=0 FLATSPLIT_HOST=127.0.0.1 FLATSPLIT_PORT=$(PORT) \
	  LLM_PROVIDER=$${LLM_PROVIDER:-off} $(PY) -m app.server

worker:
	FLATSPLIT_DATA=$(DATA) $(PY) -m app.worker

# ---- on the VM ----
build:
	docker compose build

up:
	docker compose up -d --build

up-llm: model
	docker compose --profile llm up -d --build

down:
	docker compose --profile llm down

logs:
	docker compose logs -f --tail=100 web worker

setup-token:  ## the one-time first-run token (only while no account exists)
	docker compose logs web | grep -i 'setup token' | tail -1

model:  ## download the default 3B Q4 model (about 2 GB) into ./models
	mkdir -p models
	test -f models/qwen2.5-3b-instruct-q4_k_m.gguf || curl -fL --retry 3 -o models/qwen2.5-3b-instruct-q4_k_m.gguf "$(MODEL_URL)"

backup:  ## one encrypted backup now (needs BACKUP_PASSPHRASE, 20+ chars; uploads when BACKUP_REMOTE is set)
	docker compose run --rm backup python -m app.backup

restore-drill:  ## restore the newest local archive into a temp dir; integrity_check + row counts vs the live data
	docker compose run --rm backup sh -c 'f=$$(ls -t /data/backups/flatsplit-*.tar.gz.enc | head -1) && python -m app.backup --drill $$f --live /data'

