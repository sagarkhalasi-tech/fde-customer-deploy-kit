"""The one small interface every LLM provider must offer."""

from __future__ import annotations

import json
import re
from typing import Any, Protocol, runtime_checkable

from fde_kit.models import KitError


class LLMError(KitError):
    """The LLM call failed or returned something we cannot use."""


@runtime_checkable
class LLMProvider(Protocol):
    name: str

    def complete(self, system: str, prompt: str) -> str:
        """Send a system message and a prompt, return the model's text answer."""
        ...


def extract_json(text: str) -> Any:
    """Find the first JSON object in a model answer. Handles ```json fences and extra words."""
    cleaned = re.sub(r"```(?:json)?", "", text).strip()
    start = cleaned.find("{")
    if start == -1:
        raise LLMError("the answer has no JSON object")
    try:
        data, _end = json.JSONDecoder().raw_decode(cleaned[start:])
    except json.JSONDecodeError as exc:
        raise LLMError(f"the answer is not valid JSON: {exc}") from exc
    return data
