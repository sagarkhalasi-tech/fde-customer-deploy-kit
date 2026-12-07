"""LLM providers. Use the mock for demos and tests, a real one in production."""

from __future__ import annotations

import os
from collections.abc import Mapping

from fde_kit.config import LLMSettings
from fde_kit.llm.base import LLMError, LLMProvider, extract_json
from fde_kit.llm.mock import MockLLM
from fde_kit.llm.openai_compat import OpenAICompatLLM
from fde_kit.models import ConfigError

__all__ = [
    "LLMError",
    "LLMProvider",
    "MockLLM",
    "OpenAICompatLLM",
    "build_provider",
    "extract_json",
]


def build_provider(settings: LLMSettings, environ: Mapping[str, str] | None = None) -> LLMProvider:
    """Create the provider named in the config. The API key is read from the environment only."""
    environ = os.environ if environ is None else environ
    if settings.provider == "mock":
        return MockLLM()
    api_key = environ.get(settings.api_key_env)
    if not api_key:
        raise ConfigError(
            f"llm.provider is 'openai' but environment variable {settings.api_key_env} is not set"
        )
    return OpenAICompatLLM(
        settings.base_url, settings.model, api_key, timeout=settings.timeout_seconds
    )
