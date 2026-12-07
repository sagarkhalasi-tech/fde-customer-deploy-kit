"""Common shape of a connector: something that yields raw records."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Protocol, runtime_checkable

from fde_kit.models import Record


@runtime_checkable
class Connector(Protocol):
    name: str

    def read(self) -> Iterator[Record]:
        """Yield raw records exactly as the customer system has them."""
        ...


def read_all(connector: Connector) -> list[Record]:
    return list(connector.read())
