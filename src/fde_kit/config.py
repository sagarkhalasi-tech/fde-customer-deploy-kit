"""Layered configuration.

Order (later wins):
  1. configs/base.yaml                  defaults for everybody
  2. configs/overlays/<env>.yaml        dev / staging / prod differences
  3. customers/<name>/customer.yaml     one customer's sources and rules
  4. customers/<name>/overlays/<env>.yaml   that customer, in that environment only
  5. FDE_<SECTION>__<KEY> variables     last minute overrides, e.g. FDE_LLM__PROVIDER=openai
     (a double underscore is needed, so FDE_ENV, FDE_LLM_API_KEY or FDE_SUPPORT_API_URL
     are never read as settings)
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from fde_kit.models import ConfigError

ENV_PREFIX = "FDE_"


class SourceConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    kind: Literal["csv", "json", "rest"]
    entity: Literal["customer", "ticket"]
    mapping: str
    path: str | None = None
    url: str | None = None
    records_key: str | None = None
    page_size: int = 50


class LLMSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: Literal["mock", "openai"] = "mock"
    model: str = "mock-1"
    base_url: str = "https://api.openai.com/v1"
    api_key_env: str = "FDE_LLM_API_KEY"
    timeout_seconds: float = 20.0
    enabled: bool = True


class QualitySettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_error_rate: float = Field(default=0.05, ge=0, le=1)
    contract: str | None = None


class LoggingSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    level: str = "INFO"
    format: Literal["json", "text"] = "json"


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    env: str = "dev"
    customer: str = "unnamed"
    base_dir: Path = Path(".")
    sources: list[SourceConfig] = []
    llm: LLMSettings = LLMSettings()
    quality: QualitySettings = QualitySettings()
    logging: LoggingSettings = LoggingSettings()

    def resolve(self, relative: str) -> Path:
        """Turn a path from the config into a real path (relative to the customer folder)."""
        path = Path(relative)
        return path if path.is_absolute() else self.base_dir / path


def deep_merge(base: Mapping[str, Any], extra: Mapping[str, Any]) -> dict[str, Any]:
    """Merge two dicts. Nested dicts are merged, everything else is replaced."""
    merged: dict[str, Any] = dict(base)
    for key, value in extra.items():
        if isinstance(value, Mapping) and isinstance(merged.get(key), Mapping):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def load_yaml(path: Path, *, required: bool = True) -> dict[str, Any]:
    if not path.exists():
        if required:
            raise ConfigError(f"config file not found: {path}")
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"bad YAML in {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must contain a YAML mapping at the top level")
    return data


def env_overrides(environ: Mapping[str, str]) -> dict[str, Any]:
    """FDE_LLM__PROVIDER=openai  ->  {"llm": {"provider": "openai"}}"""
    result: dict[str, Any] = {}
    for key, raw in environ.items():
        if not key.startswith(ENV_PREFIX) or "__" not in key[len(ENV_PREFIX) :]:
            continue
        parts = [p.lower() for p in key[len(ENV_PREFIX) :].split("__") if p]
        if not parts:
            continue
        cursor = result
        for part in parts[:-1]:
            cursor = cursor.setdefault(part, {})
        cursor[parts[-1]] = yaml.safe_load(raw)
    return result


def load_settings(
    customer: str,
    env: str = "dev",
    *,
    root: Path = Path("."),
    environ: Mapping[str, str] | None = None,
) -> Settings:
    """Build the final settings for one customer in one environment."""
    environ = os.environ if environ is None else environ
    customer_dir = root / "customers" / customer
    if not customer_dir.is_dir():
        raise ConfigError(f"customer folder not found: {customer_dir}")

    data = load_yaml(root / "configs" / "base.yaml", required=False)
    data = deep_merge(
        data, load_yaml(root / "configs" / "overlays" / f"{env}.yaml", required=False)
    )
    data = deep_merge(data, load_yaml(customer_dir / "customer.yaml"))
    data = deep_merge(data, load_yaml(customer_dir / "overlays" / f"{env}.yaml", required=False))
    data = deep_merge(data, env_overrides(environ))
    data["env"] = env
    data["customer"] = customer
    data["base_dir"] = customer_dir
    try:
        return Settings.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(f"invalid settings for '{customer}' ({env}): {exc}") from exc


def load_base_settings(
    env: str = "dev", *, root: Path = Path("."), environ: Mapping[str, str] | None = None
) -> Settings:
    """Settings that do not belong to a customer (base + overlay + env vars)."""
    environ = os.environ if environ is None else environ
    data = load_yaml(root / "configs" / "base.yaml", required=False)
    overlay = load_yaml(root / "configs" / "overlays" / f"{env}.yaml", required=False)
    data = deep_merge(deep_merge(data, overlay), env_overrides(environ))
    data["env"] = env
    try:
        return Settings.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(f"invalid base settings ({env}): {exc}") from exc
