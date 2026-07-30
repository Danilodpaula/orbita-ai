SHELL := /bin/sh
WORKER_ENV_FILE ?= .env.worker

.PHONY: sync format lint typecheck test check up down logs worker-config worker-up worker-down worker-logs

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
