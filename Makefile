PYTHON ?= python3
VENV := .venv
IMAGE := tg-shared-home-and-grocery-bot

.PHONY: install test lint format run check docker-build docker-up docker-down clean

install:
	python3 -m venv $(VENV)
	$(VENV)/bin/python -m pip install --upgrade pip
	$(VENV)/bin/python -m pip install -e ".[dev]"

test:
	$(PYTHON) -m pytest

lint:
	$(PYTHON) -m ruff check .

format:
	$(PYTHON) -m ruff format .

run:
	$(PYTHON) main.py

check:
	$(PYTHON) main.py --check

docker-build:
	docker build -t $(IMAGE):latest .

docker-up:
	docker compose up -d

docker-down:
	docker compose down

clean:
	rm -rf .pytest_cache .ruff_cache .coverage htmlcov build dist data
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
