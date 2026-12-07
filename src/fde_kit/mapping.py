"""Declarative mapping: customer fields -> canonical fields.

A mapping file is YAML. Example:

    entity: customer
    fields:
      email:
        source: E-mail
        transform: [strip, lower]
      signup_date:
        source: Joined
        transform:
          - to_date: "%d/%m/%Y"

No Python is needed to onboard a new customer. The FDE edits YAML only.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

import yaml

from fde_kit.models import EntitySpec, MappingError, Record, get_entity

# ---------- reading values ----------


def get_path(record: Record, path: str) -> Any:
    """Read a value. 'contact.email' goes into nested objects. Exact keys win."""
    if path in record:
        return record[path]
    current: Any = record
    for part in path.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        else:
            return None
    return current


def _empty(value: Any) -> bool:
    return value is None or (isinstance(value, str) and value.strip() == "")


# ---------- transforms ----------
# Each transform takes (value, argument) and returns a new value. None is never passed in.


def _to_number(value: Any, _arg: Any) -> float:
    if isinstance(value, bool):
        raise ValueError("boolean is not a number")
    return float(str(value).replace(",", "").replace("$", "").strip())


def _to_int(value: Any, _arg: Any) -> int:
    number = _to_number(value, None)
    if number != int(number):
        raise ValueError("not a whole number")
    return int(number)


def _to_bool(value: Any, _arg: Any) -> bool:
    text = str(value).strip().lower()
    if text in {"y", "yes", "true", "1", "t"}:
        return True
    if text in {"n", "no", "false", "0", "f"}:
        return False
    raise ValueError(f"cannot read '{value}' as yes/no")


def _to_date(value: Any, arg: Any) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    formats = [arg] if isinstance(arg, str) else list(arg or ["iso"])
    for fmt in formats:
        if fmt == "iso":
            try:
                return datetime.fromisoformat(text.replace("Z", "+00:00")).date().isoformat()
            except ValueError:
                continue
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    raise ValueError(f"'{text}' does not match date format {formats}")


def _map(value: Any, arg: Any) -> Any:
    if not isinstance(arg, dict):
        raise ValueError("map needs a dictionary")
    key = str(value).strip().lower()
    lowered = {str(k).strip().lower(): v for k, v in arg.items()}
    return lowered.get(key, value)  # unknown values stay as they are, quality will flag them


def _regex(value: Any, arg: Any) -> str:
    pattern = arg["pattern"] if isinstance(arg, dict) else str(arg)
    group = arg.get("group", 1) if isinstance(arg, dict) else 1
    match = re.search(pattern, str(value))
    if not match:
        raise ValueError(f"'{value}' does not match /{pattern}/")
    return match.group(group)


TRANSFORMS: dict[str, Callable[[Any, Any], Any]] = {
    "strip": lambda v, _a: str(v).strip(),
    "lower": lambda v, _a: str(v).lower(),
    "upper": lambda v, _a: str(v).upper(),
    "title": lambda v, _a: str(v).title(),
    "collapse_spaces": lambda v, _a: re.sub(r"\s+", " ", str(v)).strip(),
    "digits_plus": lambda v, _a: re.sub(r"(?!^\+)[^\d]", "", str(v).strip()),
    "to_str": lambda v, _a: str(v),
    "to_int": _to_int,
    "to_number": _to_number,
    "to_bool": _to_bool,
    "to_date": _to_date,
    "divide": lambda v, a: _to_number(v, None) / float(a),
    "round": lambda v, a: round(_to_number(v, None), int(a)),
    "map": _map,
    "regex": _regex,
    "truncate": lambda v, a: str(v)[: int(a)],
}


def _normalise_step(step: Any) -> tuple[str, Any]:
    if isinstance(step, str):
        return step, None
    if isinstance(step, dict) and len(step) == 1:
        name, arg = next(iter(step.items()))
        return str(name), arg
    raise MappingError(f"a transform must be a name or a one-key object, got: {step!r}")


# ---------- rules ----------


@dataclass
class FieldRule:
    target: str
    sources: list[str] = field(default_factory=list)
    steps: list[tuple[str, Any]] = field(default_factory=list)
    template: str | None = None
    default: Any = None
    const: Any = None
    has_const: bool = False


@dataclass
class MappingResult:
    record: Record
    issues: list[str]


@dataclass
class Mapping:
    entity: EntitySpec
    rules: list[FieldRule]
    name: str = "mapping"

    def apply(self, raw: Record) -> MappingResult:
        out: Record = {name: None for name in self.entity.field_names()}
        issues: list[str] = []
        for rule in self.rules:
            out[rule.target] = self._apply_rule(rule, raw, issues)
        return MappingResult(out, issues)

    def apply_all(self, rows: Iterable[Record]) -> list[MappingResult]:
        return [self.apply(row) for row in rows]

    def _apply_rule(self, rule: FieldRule, raw: Record, issues: list[str]) -> Any:
        if rule.has_const:
            return rule.const
        values = [get_path(raw, s) for s in rule.sources]
        if rule.template is not None:
            value: Any = None
            if values and not any(_empty(v) for v in values):
                value = rule.template.format(*[str(v).strip() for v in values])
        else:
            value = values[0] if values else None
        if _empty(value):
            return rule.default
        for name, arg in rule.steps:
            try:
                value = TRANSFORMS[name](value, arg)
            except (ValueError, TypeError, KeyError) as exc:
                issues.append(f"{rule.target}: {name} failed ({exc})")
                return rule.default
        return value


# ---------- loading ----------


def parse_mapping(data: dict[str, Any], name: str = "mapping") -> Mapping:
    if not isinstance(data, dict) or "entity" not in data or "fields" not in data:
        raise MappingError(f"{name}: needs 'entity' and 'fields'")
    try:
        entity = get_entity(str(data["entity"]))
    except Exception as exc:
        raise MappingError(f"{name}: {exc}") from exc
    fields = data["fields"]
    if not isinstance(fields, dict) or not fields:
        raise MappingError(f"{name}: 'fields' must be a non-empty object")

    rules: list[FieldRule] = []
    for target, spec in fields.items():
        if entity.get(target) is None:
            raise MappingError(
                f"{name}: '{target}' is not a canonical {entity.name} field "
                f"(choose from: {', '.join(entity.field_names())})"
            )
        rules.append(_parse_rule(name, target, spec))

    missing = [f for f in entity.required_names() if f not in fields]
    if missing:
        raise MappingError(f"{name}: required fields not mapped: {', '.join(missing)}")
    return Mapping(entity=entity, rules=rules, name=name)


def _parse_rule(name: str, target: str, spec: Any) -> FieldRule:
    if isinstance(spec, str):
        spec = {"source": spec}
    if not isinstance(spec, dict):
        raise MappingError(f"{name}: field '{target}' must be a string or an object")
    unknown = set(spec) - {"source", "sources", "template", "transform", "default", "const"}
    if unknown:
        raise MappingError(f"{name}: field '{target}' has unknown keys: {sorted(unknown)}")

    rule = FieldRule(target=target, default=spec.get("default"))
    if "const" in spec:
        rule.const, rule.has_const = spec["const"], True
        return rule
    sources = spec.get("sources", [spec["source"]] if "source" in spec else [])
    if not sources or not all(isinstance(s, str) for s in sources):
        raise MappingError(f"{name}: field '{target}' needs 'source', 'sources' or 'const'")
    rule.sources = list(sources)
    if "template" in spec:
        rule.template = str(spec["template"])
    elif len(sources) > 1:
        raise MappingError(f"{name}: field '{target}' has many sources but no 'template'")
    steps = spec.get("transform", [])
    if not isinstance(steps, list):
        steps = [steps]
    for step in steps:
        step_name, arg = _normalise_step(step)
        if step_name not in TRANSFORMS:
            raise MappingError(
                f"{name}: field '{target}' uses unknown transform '{step_name}' "
                f"(known: {', '.join(sorted(TRANSFORMS))})"
            )
        rule.steps.append((step_name, arg))
    return rule


def load_mapping(path: str | Path) -> Mapping:
    path = Path(path)
    if not path.is_file():
        raise MappingError(f"mapping file not found: {path}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise MappingError(f"bad YAML in {path}: {exc}") from exc
    return parse_mapping(data, name=path.name)
