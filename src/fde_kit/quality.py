"""Data quality checks and contract tests.

Two layers:
  1. Built-in checks come from the canonical model (required, type, enum, unique key).
  2. A per-customer contract (YAML) adds business rules: ranges, patterns, row counts,
     null rates, and links between entities (a ticket must point to a real customer).

A row with any *error* is rejected (quarantined). A *warning* is only reported.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from fde_kit.config import load_yaml
from fde_kit.models import ConfigError, EntitySpec, FieldSpec, Record, get_entity

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")


# ---------- contract (YAML) ----------


class RuleSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    field: str
    min: float | None = None
    max: float | None = None
    regex: str | None = None
    one_of: list[str] | None = Field(default=None, alias="in")
    min_length: int | None = None
    max_length: int | None = None
    not_future: bool = False
    severity: Literal["error", "warning"] = "error"


class ReferenceSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field: str
    entity: str


class EntityContract(BaseModel):
    model_config = ConfigDict(extra="forbid")

    min_rows: int = 0
    unique: list[str] = []
    rules: list[RuleSpec] = []
    max_null_rate: dict[str, float] = {}
    references: list[ReferenceSpec] = []


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entities: dict[str, EntityContract] = {}

    def for_entity(self, name: str) -> EntityContract:
        return self.entities.get(name, EntityContract())


def load_contract(path: str | Path | None) -> Contract:
    if path is None:
        return Contract()
    data = load_yaml(Path(path))
    try:
        contract = Contract.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(f"invalid contract {path}: {exc}") from exc
    for name, entity_contract in contract.entities.items():
        entity = get_entity(name)
        used = [r.field for r in entity_contract.rules] + entity_contract.unique
        used += list(entity_contract.max_null_rate) + [r.field for r in entity_contract.references]
        for field_name in used:
            if entity.get(field_name) is None:
                raise ConfigError(f"contract {path}: '{field_name}' is not a {name} field")
    return contract


# ---------- results ----------


@dataclass
class Issue:
    entity: str
    row: int | None
    field: str | None
    rule: str
    message: str
    severity: str = "error"

    def to_dict(self) -> dict[str, Any]:
        return {
            "entity": self.entity,
            "row": self.row,
            "field": self.field,
            "rule": self.rule,
            "message": self.message,
            "severity": self.severity,
        }


@dataclass
class ContractCheck:
    name: str
    passed: bool
    detail: str = ""
    blocking: bool = True  # a failed non-blocking check is shown, but does not fail the run


@dataclass
class RejectedRow:
    row: int
    record: Record
    issues: list[Issue]


@dataclass
class ValidationResult:
    entity: str
    source: str
    total: int
    clean: list[Record] = field(default_factory=list)
    rejected: list[RejectedRow] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)
    checks: list[ContractCheck] = field(default_factory=list)

    @property
    def error_rate(self) -> float:
        return len(self.rejected) / self.total if self.total else 0.0

    @property
    def checks_passed(self) -> bool:
        return all(c.passed or not c.blocking for c in self.checks)


# ---------- built-in checks ----------


def _is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and value.strip() == "")


def check_type(spec: FieldSpec, value: Any) -> str | None:
    """Return a message if value does not fit the field type, else None."""
    if spec.type in ("string", "email", "enum", "date") and not isinstance(value, str):
        return f"expected text, got {type(value).__name__}"
    if spec.type == "email" and not EMAIL_RE.match(value):
        return f"'{value}' is not a valid email"
    if spec.type == "enum" and value not in spec.choices:
        return f"'{value}' is not one of {list(spec.choices)}"
    if spec.type == "date":
        try:
            date.fromisoformat(value)
        except ValueError:
            return f"'{value}' is not an ISO date (YYYY-MM-DD)"
    if spec.type == "integer" and (isinstance(value, bool) or not isinstance(value, int)):
        return f"'{value}' is not a whole number"
    if spec.type == "number" and (isinstance(value, bool) or not isinstance(value, int | float)):
        return f"'{value}' is not a number"
    if spec.type == "bool" and not isinstance(value, bool):
        return f"'{value}' is not true/false"
    return None


def _check_rule(rule: RuleSpec, value: Any) -> str | None:
    is_number = isinstance(value, int | float) and not isinstance(value, bool)
    if rule.min is not None and is_number and value < rule.min:
        return f"{value} is below the minimum {rule.min:g}"
    if rule.max is not None and is_number and value > rule.max:
        return f"{value} is above the maximum {rule.max:g}"
    if rule.regex is not None and not re.search(rule.regex, str(value)):
        return f"'{value}' does not match /{rule.regex}/"
    if rule.one_of is not None and value not in rule.one_of:
        return f"'{value}' is not one of {rule.one_of}"
    if rule.min_length is not None and len(str(value)) < rule.min_length:
        return f"text is shorter than {rule.min_length}"
    if rule.max_length is not None and len(str(value)) > rule.max_length:
        return f"text is longer than {rule.max_length}"
    if rule.not_future and str(value) > date.today().isoformat():
        return f"date {value} is in the future"
    return None


def rule_name(rule: RuleSpec) -> str:
    for attr in ("min", "max", "regex", "one_of", "min_length", "max_length"):
        if getattr(rule, attr) is not None:
            return f"contract:{attr}"
    return "contract:not_future"


# ---------- main entry ----------


def validate_entity(
    entity_name: str,
    records: list[Record],
    contract: Contract | None = None,
    *,
    source: str = "",
    reference_keys: Mapping[str, set[str]] | None = None,
) -> ValidationResult:
    """Validate mapped records of one entity."""
    entity: EntitySpec = get_entity(entity_name)
    rules = (contract or Contract()).for_entity(entity_name)
    result = ValidationResult(entity=entity_name, source=source, total=len(records))
    per_row: dict[int, list[Issue]] = {}

    def add(row: int | None, field_name: str | None, rule: str, message: str, sev: str = "error"):
        issue = Issue(entity_name, row, field_name, rule, message, sev)
        result.issues.append(issue)
        if row is not None:
            per_row.setdefault(row, []).append(issue)

    seen: dict[str, set[Any]] = {name: set() for name in {entity.key, *rules.unique} if name}
    for row, record in enumerate(records, start=1):
        for spec in entity.fields:
            value = record.get(spec.name)
            if _is_blank(value):
                if spec.required:
                    add(row, spec.name, "required", f"{spec.name} is missing")
                continue
            problem = check_type(spec, value)
            if problem:
                add(row, spec.name, "type", f"{spec.name}: {problem}")
        for name, values in seen.items():
            value = record.get(name)
            if _is_blank(value):
                continue
            if value in values:
                add(row, name, "unique", f"{name} '{value}' appears more than once")
            values.add(value)
        for rule in rules.rules:
            value = record.get(rule.field)
            if _is_blank(value) or check_type(entity.get(rule.field), value):  # type: ignore[arg-type]
                continue
            problem = _check_rule(rule, value)
            if problem:
                add(row, rule.field, rule_name(rule), f"{rule.field}: {problem}", rule.severity)
        for ref in rules.references:
            value = record.get(ref.field)
            known = (reference_keys or {}).get(ref.entity)
            if known is not None and not _is_blank(value) and value not in known:
                add(row, ref.field, "reference", f"{ref.field} '{value}' not found in {ref.entity}")

    _dataset_checks(entity, records, rules, result, reference_keys)
    for row, record in enumerate(records, start=1):
        row_issues = per_row.get(row, [])
        if any(i.severity == "error" for i in row_issues):
            result.rejected.append(RejectedRow(row, record, row_issues))
        else:
            result.clean.append(record)
    return result


def _dataset_checks(
    entity: EntitySpec,
    records: list[Record],
    rules: EntityContract,
    result: ValidationResult,
    reference_keys: Mapping[str, set[str]] | None,
) -> None:
    total = len(records)
    if rules.min_rows:
        ok = total >= rules.min_rows
        result.checks.append(
            ContractCheck("min_rows", ok, f"{total} rows, need at least {rules.min_rows}")
        )
    for name in rules.unique:
        dupes = [i for i in result.issues if i.rule == "unique" and i.field == name]
        result.checks.append(
            ContractCheck(
                f"unique:{name}",
                not dupes,
                f"{len(dupes)} duplicate row(s) rejected",
                blocking=False,  # the duplicate rows are already rejected and counted
            )
        )
    for name, limit in rules.max_null_rate.items():
        nulls = sum(1 for r in records if _is_blank(r.get(name)))
        rate = nulls / total if total else 0.0
        result.checks.append(
            ContractCheck(
                f"null_rate:{name}", rate <= limit, f"{rate:.0%} empty, limit {limit:.0%}"
            )
        )
    for ref in rules.references:
        if reference_keys is None or ref.entity not in reference_keys:
            result.checks.append(
                ContractCheck(f"reference:{ref.field}", True, f"skipped, no {ref.entity} data")
            )
            continue
        broken = [i for i in result.issues if i.rule == "reference" and i.field == ref.field]
        result.checks.append(
            ContractCheck(
                f"reference:{ref.field}->{ref.entity}", not broken, f"{len(broken)} broken link(s)"
            )
        )


def issue_summary(issues: list[Issue]) -> dict[str, int]:
    return dict(Counter(f"{i.entity}.{i.field or '-'}:{i.rule}" for i in issues))
