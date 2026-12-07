"""Connectors read raw customer data from files or APIs."""

from __future__ import annotations

import os

import httpx

from fde_kit.config import Settings, SourceConfig
from fde_kit.connectors.base import Connector, read_all
from fde_kit.connectors.files import CsvConnector, JsonConnector
from fde_kit.connectors.rest import RestConnector
from fde_kit.models import ConfigError

__all__ = [
    "Connector",
    "CsvConnector",
    "JsonConnector",
    "RestConnector",
    "build_connector",
    "read_all",
]


def build_connector(
    source: SourceConfig, settings: Settings, client: httpx.Client | None = None
) -> Connector:
    """Create the right connector for one source in the customer config."""
    if source.kind in ("csv", "json"):
        if not source.path:
            raise ConfigError(f"source '{source.name}' needs a 'path'")
        path = settings.resolve(source.path)
        if source.kind == "csv":
            return CsvConnector(path, name=source.name)
        return JsonConnector(path, name=source.name, records_key=source.records_key)
    prefix = f"FDE_{source.name.upper().replace('-', '_')}"
    url = os.environ.get(f"{prefix}_URL") or source.url  # an env var can point at another host
    if not url:
        raise ConfigError(f"source '{source.name}' needs a 'url'")
    api_key = os.environ.get(f"{prefix}_API_KEY")
    headers = {"X-API-Key": api_key} if api_key else {}
    return RestConnector(
        url,
        name=source.name,
        client=client,
        headers=headers,
        records_key=source.records_key or "data",
        page_size=source.page_size,
    )
