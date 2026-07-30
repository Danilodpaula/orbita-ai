SHELL := /bin/sh
WORKER_ENV_FILE ?= .env.worker
LOGS_ENV_FILE ?= .env.logs
WORKER_LOGS_ENV_FILE ?= .env.worker.logs

.PHONY: sync format lint typecheck test check up down logs worker-config worker-up worker-down worker-logs logs-config logs-up logs-down logs-tail worker-logs-config worker-logs-up worker-logs-down worker-logs-tail

sync:
	uv sync --all-groups

format:
	uv run ruff format .
	uv run ruff check . --fix

lint:
	uv run ruff format --check .
	uv run ruff check .

typecheck:
	uv run pyright

test:
	uv run pytest

check: lint typecheck test

up:
	docker compose up --build

down:
	docker compose down

logs:
	docker compose logs -f

worker-config:
	docker compose --env-file $(WORKER_ENV_FILE) -f compose.worker.yaml config --quiet

worker-up:
	docker compose --env-file $(WORKER_ENV_FILE) -f compose.worker.yaml up --build -d

worker-down:
	docker compose --env-file $(WORKER_ENV_FILE) -f compose.worker.yaml down

worker-logs:
	docker compose --env-file $(WORKER_ENV_FILE) -f compose.worker.yaml logs -f

logs-config:
	docker compose --env-file $(LOGS_ENV_FILE) -f compose.logs.yaml config --quiet

logs-up:
	docker compose --env-file $(LOGS_ENV_FILE) -f compose.logs.yaml up -d

logs-down:
	docker compose --env-file $(LOGS_ENV_FILE) -f compose.logs.yaml down

logs-tail:
	docker compose --env-file $(LOGS_ENV_FILE) -f compose.logs.yaml logs -f

worker-logs-config:
	docker compose --env-file $(WORKER_LOGS_ENV_FILE) -f compose.worker.logs.yaml config --quiet

worker-logs-up:
	docker compose --env-file $(WORKER_LOGS_ENV_FILE) -f compose.worker.logs.yaml up -d

worker-logs-down:
	docker compose --env-file $(WORKER_LOGS_ENV_FILE) -f compose.worker.logs.yaml down

worker-logs-tail:
	docker compose --env-file $(WORKER_LOGS_ENV_FILE) -f compose.worker.logs.yaml logs -f
