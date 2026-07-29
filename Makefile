SHELL := /bin/sh

.PHONY: sync format lint typecheck test check up down logs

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
