.PHONY: install lint test run-acme run-globex serve docker-build up

install:
	pip install -e ".[dev]"

lint:
	ruff check src tests
	ruff format --check src tests

test:
	pytest --cov=fde_kit --cov-report=term-missing

run-acme:
	fde-kit run acme-retail

run-globex:
	fde-kit run globex-telecom --use-mock-api

serve:
	fde-kit serve

docker-build:
	docker build -t fde-customer-deploy-kit:local .

up:
	docker compose up --build
