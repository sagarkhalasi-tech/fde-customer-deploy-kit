"""The platform's canonical data model.

Every customer sends data in their own shape. The platform wants one shape.
This file describes that one shape. Mapping files (YAML) translate into it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

Record = dict[str, Any]

FIELD_TYPES = ("string", "integer", "number", "date", "bool", "email", "enum")


class KitError(Exception):
    """Base error for the toolkit."""


class ConfigError(KitError):
    """The configuration is missing or wrong."""


class ConnectorError(KitError):
    """A data source could not be read."""


class MappingError(KitError):
    """A mapping file is invalid."""


@dataclass(frozen=True)
class FieldSpec:
    name: str
    type: str = "string"
    required: bool = False
    description: str = ""
    choices: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.type not in FIELD_TYPES:
            raise ValueError(f"unknown field type: {self.type}")
        if self.type == "enum" and not self.choices:
            raise ValueError(f"enum field '{self.name}' needs choices")


@dataclass(frozen=True)
class EntitySpec:
    name: str
    description: str
    fields: tuple[FieldSpec, ...] = field(default_factory=tuple)
    key: str = ""

    def field_names(self) -> list[str]:
        return [f.name for f in self.fields]

    def get(self, name: str) -> FieldSpec | None:
        return next((f for f in self.fields if f.name == name), None)

    def required_names(self) -> list[str]:
        return [f.name for f in self.fields if f.required]


CUSTOMER = EntitySpec(
    name="customer",
    description="A person or company that buys from the enterprise customer.",
    key="customer_id",
    fields=(
        FieldSpec("customer_id", "string", True, "Stable id of the customer"),
        FieldSpec("full_name", "string", True, "Full name, trimmed"),
        FieldSpec("email", "email", True, "Lower case email"),
        FieldSpec("phone", "string", False, "Phone number, digits and +"),
        FieldSpec("country", "string", False, "ISO 3166 alpha-2 country code"),
        FieldSpec("signup_date", "date", False, "ISO date, YYYY-MM-DD"),
        FieldSpec("status", "enum", True, "Account state", ("active", "inactive", "churned")),
        FieldSpec("lifetime_value", "number", False, "Total spend in USD"),
    ),
)

TICKET = EntitySpec(
    name="ticket",
    description="A support request raised by a customer.",
    key="ticket_id",
    fields=(
        FieldSpec("ticket_id", "string", True, "Stable id of the ticket"),
        FieldSpec("customer_id", "string", True, "Who raised the ticket"),
        FieldSpec("subject", "string", True, "Short title"),
        FieldSpec("body", "string", False, "Full message"),
        FieldSpec("created_at", "date", False, "ISO date, YYYY-MM-DD"),
        FieldSpec("priority", "enum", True, "Urgency", ("low", "medium", "high", "urgent")),
        FieldSpec(
            "category",
            "enum",
            False,
            "Topic of the ticket",
            ("billing", "technical", "account", "shipping", "other"),
        ),
    ),
)

ENTITIES: dict[str, EntitySpec] = {CUSTOMER.name: CUSTOMER, TICKET.name: TICKET}


def get_entity(name: str) -> EntitySpec:
    try:
        return ENTITIES[name]
    except KeyError:
        known = ", ".join(sorted(ENTITIES))
        raise KitError(f"unknown entity '{name}'. Known entities: {known}") from None
