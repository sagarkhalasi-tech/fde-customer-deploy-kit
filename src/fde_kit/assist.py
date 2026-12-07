"""LLM-assisted steps. The LLM suggests, the code checks, the human decides.

1. suggest_mappings: look at a new customer's columns and propose a YAML mapping draft.
2. classify_tickets: give each support ticket a category.

Guardrails: answers are parsed as JSON, every value is checked against the canonical model,
and anything invalid is dropped or replaced by a safe default ("other").
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import yaml

from fde_kit.llm import LLMError, LLMProvider, extract_json
from fde_kit.models import Record, get_entity

SYSTEM = (
    "You help a Forward Deployed Engineer onboard a customer onto a data platform. "
    "Answer with one JSON object only. Do not add explanations outside the JSON."
)

# default clean-up steps for a suggested mapping, by canonical type
DEFAULT_STEPS: dict[str, list[Any]] = {
    "string": ["strip"],
    "email": ["strip", "lower"],
    "number": ["to_number"],
    "integer": ["to_int"],
    "date": [{"to_date": "iso"}],
    "bool": ["to_bool"],
    "enum": ["strip", "lower"],
}


def flatten_columns(rows: list[Record], max_samples: int = 5) -> dict[str, list[str]]:
    """Column name -> a few sample values. Nested objects become 'a.b' names."""
    columns: dict[str, list[str]] = {}

    def walk(prefix: str, value: Any, bucket: dict[str, list[str]]) -> None:
        if isinstance(value, dict):
            for key, inner in value.items():
                walk(f"{prefix}.{key}" if prefix else str(key), inner, bucket)
        else:
            bucket.setdefault(prefix, [])
            if value not in (None, "") and len(bucket[prefix]) < max_samples:
                bucket[prefix].append(str(value))

    for row in rows:
        walk("", row, columns)
    return columns


# ---------- 1. mapping suggestions ----------


@dataclass
class MappingSuggestion:
    target: str
    source: str
    confidence: float
    reason: str


def suggest_mappings(
    llm: LLMProvider, entity_name: str, sample_rows: list[Record], *, max_samples: int = 5
) -> list[MappingSuggestion]:
    entity = get_entity(entity_name)
    columns = flatten_columns(sample_rows, max_samples)
    payload = {
        "entity": entity.name,
        "canonical_fields": [
            {"name": f.name, "type": f.type, "description": f.description} for f in entity.fields
        ],
        "columns": columns,
    }
    prompt = (
        "Match each customer column to the platform field it should fill. "
        'Reply as {"suggestions": [{"target", "source", "confidence", "reason"}]}. '
        "Use only the given columns and fields.\n"
        f"TASK: suggest_mapping\nINPUT: {json.dumps(payload)}"
    )
    data = extract_json(llm.complete(SYSTEM, prompt))
    raw = data.get("suggestions") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        raise LLMError("answer has no 'suggestions' list")

    suggestions: list[MappingSuggestion] = []
    seen_targets: set[str] = set()
    seen_sources: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        target, source = item.get("target"), item.get("source")
        if entity.get(str(target)) is None or source not in columns:
            continue  # the model invented a field or a column: drop it
        if target in seen_targets or source in seen_sources:
            continue
        try:
            confidence = min(max(float(item.get("confidence", 0)), 0.0), 1.0)
        except (TypeError, ValueError):
            confidence = 0.0
        seen_targets.add(str(target))
        seen_sources.add(str(source))
        suggestions.append(
            MappingSuggestion(str(target), str(source), confidence, str(item.get("reason", "")))
        )
    return sorted(suggestions, key=lambda s: -s.confidence)


def suggestions_to_yaml(
    entity_name: str, suggestions: list[MappingSuggestion], *, min_confidence: float = 0.5
) -> str:
    """Write a draft mapping file. A human must review it before it is used."""
    entity = get_entity(entity_name)
    fields: dict[str, Any] = {}
    for s in suggestions:
        if s.confidence < min_confidence:
            continue
        spec = entity.get(s.target)
        steps = DEFAULT_STEPS.get(spec.type if spec else "string", [])
        fields[s.target] = {"source": s.source, "transform": list(steps)}
    mapped = set(fields)
    todo = [f for f in entity.required_names() if f not in mapped]
    header = "# DRAFT written by the LLM assistant. Review every line before use.\n"
    if todo:
        header += f"# TODO: required fields without a match: {', '.join(todo)}\n"
    body = yaml.safe_dump({"entity": entity_name, "fields": fields}, sort_keys=False)
    return header + body


# ---------- 2. ticket classification ----------


@dataclass
class Classification:
    ticket_id: str
    category: str
    confidence: float
    origin: str  # "llm", "fallback" (LLM answer unusable) or "existing"


def _classify_one(llm: LLMProvider, ticket: Record, choices: tuple[str, ...]) -> tuple[str, float]:
    payload = {
        "subject": ticket.get("subject") or "",
        "body": ticket.get("body") or "",
        "choices": list(choices),
    }
    prompt = (
        'Pick the best category for this support ticket. Reply as {"category", "confidence"}.\n'
        f"TASK: classify_ticket\nINPUT: {json.dumps(payload)}"
    )
    data = extract_json(llm.complete(SYSTEM, prompt))
    category = data.get("category") if isinstance(data, dict) else None
    if category not in choices:
        raise LLMError(f"category {category!r} is not allowed")
    try:
        confidence = min(max(float(data.get("confidence", 0.0)), 0.0), 1.0)
    except (TypeError, ValueError):
        confidence = 0.0
    return str(category), confidence


def classify_tickets(
    llm: LLMProvider,
    tickets: list[Record],
    *,
    min_confidence: float = 0.0,
    retries: int = 1,
) -> list[Classification]:
    """Return one Classification per ticket (same order). Never raises for one bad answer."""
    choices = get_entity("ticket").get("category").choices  # type: ignore[union-attr]
    cache: dict[tuple[str, str], tuple[str, float, str]] = {}
    results: list[Classification] = []
    for ticket in tickets:
        ticket_id = str(ticket.get("ticket_id") or "")
        if ticket.get("category"):
            results.append(Classification(ticket_id, str(ticket["category"]), 1.0, "existing"))
            continue
        key = (str(ticket.get("subject") or ""), str(ticket.get("body") or ""))
        if key not in cache:
            cache[key] = _classify_with_retry(llm, ticket, choices, retries, min_confidence)
        category, confidence, origin = cache[key]
        results.append(Classification(ticket_id, category, confidence, origin))
    return results


def _classify_with_retry(
    llm: LLMProvider,
    ticket: Record,
    choices: tuple[str, ...],
    retries: int,
    min_confidence: float,
) -> tuple[str, float, str]:
    for _attempt in range(retries + 1):
        try:
            category, confidence = _classify_one(llm, ticket, choices)
        except LLMError:
            continue
        if confidence < min_confidence:
            return "other", confidence, "fallback"
        return category, confidence, "llm"
    return "other", 0.0, "fallback"


def apply_categories(tickets: list[Record], results: list[Classification]) -> list[Record]:
    """Return new ticket records with 'category' filled in."""
    return [{**t, "category": r.category} for t, r in zip(tickets, results, strict=True)]
