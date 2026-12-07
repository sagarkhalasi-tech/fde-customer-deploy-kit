import pytest

from fde_kit.config import deep_merge, env_overrides, load_settings
from fde_kit.models import ConfigError


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture()
def project(tmp_path):
    write(tmp_path / "configs/base.yaml", "logging:\n  level: INFO\nllm:\n  provider: mock\n")
    write(tmp_path / "configs/overlays/prod.yaml", "logging:\n  level: WARNING\n  format: json\n")
    write(
        tmp_path / "customers/acme/customer.yaml",
        "quality:\n  max_error_rate: 0.1\n"
        "sources:\n"
        "  - name: people\n    kind: csv\n    entity: customer\n"
        "    mapping: mapping.yaml\n    path: data/people.csv\n",
    )
    return tmp_path


def test_deep_merge_merges_nested_and_replaces_lists():
    merged = deep_merge({"a": {"b": 1, "c": 2}, "l": [1]}, {"a": {"c": 3}, "l": [2]})
    assert merged == {"a": {"b": 1, "c": 3}, "l": [2]}


def test_layers_apply_in_order(project):
    settings = load_settings("acme", "prod", root=project, environ={})
    assert settings.logging.level == "WARNING"  # overlay beats base
    assert settings.quality.max_error_rate == 0.1  # customer file
    assert settings.sources[0].name == "people"
    assert settings.env == "prod"
    assert settings.resolve("data/people.csv") == project / "customers/acme/data/people.csv"


def test_env_vars_win(project):
    settings = load_settings(
        "acme",
        "dev",
        root=project,
        environ={"FDE_LLM__PROVIDER": "openai", "FDE_LOGGING__LEVEL": "DEBUG"},
    )
    assert settings.llm.provider == "openai"
    assert settings.logging.level == "DEBUG"


def test_env_overrides_ignores_unrelated_and_secret_key():
    result = env_overrides(
        {"PATH": "/bin", "FDE_LLM_API_KEY": "secret", "FDE_QUALITY__MAX_ERROR_RATE": "0.2"}
    )
    assert result == {"quality": {"max_error_rate": 0.2}}


def test_missing_customer(project):
    with pytest.raises(ConfigError, match="customer folder not found"):
        load_settings("ghost", root=project, environ={})


def test_invalid_value_is_reported(project):
    with pytest.raises(ConfigError, match="invalid settings"):
        load_settings("acme", root=project, environ={"FDE_QUALITY__MAX_ERROR_RATE": "5"})


def test_bad_yaml(project):
    write(project / "customers/acme/customer.yaml", "a: [unclosed")
    with pytest.raises(ConfigError, match="bad YAML"):
        load_settings("acme", root=project, environ={})


def test_customer_overlay_applies_only_in_its_environment(project):
    write(project / "customers/acme/overlays/prod.yaml", "quality:\n  max_error_rate: 0.01\n")
    assert load_settings("acme", "prod", root=project, environ={}).quality.max_error_rate == 0.01
    assert load_settings("acme", "dev", root=project, environ={}).quality.max_error_rate == 0.1


def test_env_vars_beat_the_customer_overlay(project):
    write(project / "customers/acme/overlays/prod.yaml", "quality:\n  max_error_rate: 0.01\n")
    settings = load_settings(
        "acme", "prod", root=project, environ={"FDE_QUALITY__MAX_ERROR_RATE": "0.2"}
    )
    assert settings.quality.max_error_rate == 0.2


def test_single_underscore_variables_are_not_settings(project):
    environ = {
        "FDE_ENV": "prod",
        "FDE_LLM_API_KEY": "secret",
        "FDE_SUPPORT_API_URL": "http://x",
        "FDE_SUPPORT_API_API_KEY": "k",
    }
    assert env_overrides(environ) == {}
    assert load_settings("acme", "dev", root=project, environ=environ).env == "dev"
