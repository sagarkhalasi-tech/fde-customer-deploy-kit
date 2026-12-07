"""Checks on the deployment files, so a typo is caught before a customer meeting."""

from pathlib import Path

import pytest
import yaml

from fde_kit.config import load_settings

ROOT = Path(__file__).resolve().parent.parent
ENVIRONMENTS = ["dev", "staging", "prod"]
CUSTOMERS = sorted(p.name for p in (ROOT / "customers").iterdir() if p.is_dir())


def read_env_file(path: Path) -> dict[str, str]:
    pairs = (
        line.split("=", 1)
        for line in path.read_text().splitlines()
        if line.strip() and not line.startswith("#")
    )
    return {key: value for key, value in pairs}


@pytest.mark.parametrize("customer", CUSTOMERS)
@pytest.mark.parametrize("env", ENVIRONMENTS)
def test_every_customer_loads_in_every_environment(customer, env):
    settings = load_settings(customer, env, root=ROOT, environ={})
    assert settings.env == env and settings.sources


def test_environment_differences():
    dev = load_settings("acme-retail", "dev", root=ROOT, environ={})
    prod = load_settings("acme-retail", "prod", root=ROOT, environ={})
    assert (dev.logging.format, dev.llm.provider) == ("text", "mock")
    assert (prod.logging.format, prod.llm.provider) == ("json", "openai")
    assert dev.quality.max_error_rate == 0.4  # first load
    assert prod.quality.max_error_rate == 0.02  # go-live rule from the customer overlay


def test_globex_staging_overlay():
    staging = load_settings("globex-telecom", "staging", root=ROOT, environ={})
    assert staging.quality.max_error_rate == 0.3


def test_compose_file_shape():
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    assert set(compose["services"]) == {"api", "mock-customer-api"}
    api = compose["services"]["api"]
    assert "8000:8000" in api["ports"]
    assert "${FDE_ENV_FILE:-deploy/env/dev.env}" == api["env_file"]


@pytest.mark.parametrize("name", ["dev.env", "staging.env", "prod.env.example"])
def test_env_files_have_an_environment_and_no_secrets(name):
    values = read_env_file(ROOT / "deploy/env" / name)
    assert values["FDE_ENV"] in ENVIRONMENTS
    assert not values.get("FDE_LLM_API_KEY")  # keys are never stored in git


def test_dockerfile_basics():
    text = (ROOT / "Dockerfile").read_text()
    assert "USER fde" in text and "HEALTHCHECK" in text and "EXPOSE 8000" in text
    assert "/healthz" in text


def test_prod_env_file_is_ignored_by_git_and_docker():
    assert "deploy/env/prod.env" in (ROOT / ".gitignore").read_text().splitlines()
    assert "deploy/env/prod.env" in (ROOT / ".dockerignore").read_text().splitlines()


def test_ci_has_docker_job():
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    assert {"lint-and-test", "docker"} <= set(ci["jobs"])
