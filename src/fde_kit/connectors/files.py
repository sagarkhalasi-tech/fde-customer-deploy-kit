"""File connectors: CSV, JSON and JSON Lines."""

from __future__ import annotations

import csv
import json
from collections.abc import Iterator
from pathlib import Path

from fde_kit.models import ConnectorError, Record


def _check_exists(path: Path) -> None:
    if not path.is_file():
        raise ConnectorError(f"file not found: {path}")


class CsvConnector:
    """Read a CSV file. Headers are trimmed. A BOM from Excel is ignored."""

    def __init__(self, path: str | Path, name: str = "csv", delimiter: str = ",") -> None:
        self.path = Path(path)
        self.name = name
        self.delimiter = delimiter

    def read(self) -> Iterator[Record]:
        _check_exists(self.path)
        with self.path.open(newline="", encoding="utf-8-sig") as handle:
            reader = csv.DictReader(handle, delimiter=self.delimiter)
            if reader.fieldnames is None:
                raise ConnectorError(f"CSV file is empty: {self.path}")
            reader.fieldnames = [h.strip() for h in reader.fieldnames]
            for row in reader:
                yield {k: v for k, v in row.items() if k is not None}


class JsonConnector:
    """Read JSON (a list, or an object holding a list) or JSON Lines (.jsonl)."""

    def __init__(
        self, path: str | Path, name: str = "json", records_key: str | None = None
    ) -> None:
        self.path = Path(path)
        self.name = name
        self.records_key = records_key

    def read(self) -> Iterator[Record]:
        _check_exists(self.path)
        text = self.path.read_text(encoding="utf-8-sig")
        if self.path.suffix == ".jsonl":
            yield from self._read_lines(text)
            return
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ConnectorError(f"invalid JSON in {self.path}: {exc}") from exc
        if self.records_key:
            if not isinstance(data, dict) or self.records_key not in data:
                raise ConnectorError(f"key '{self.records_key}' not found in {self.path}")
            data = data[self.records_key]
        if not isinstance(data, list):
            raise ConnectorError(f"expected a list of records in {self.path}")
        for item in data:
            if not isinstance(item, dict):
                raise ConnectorError(f"every record must be an object in {self.path}")
            yield item

    def _read_lines(self, text: str) -> Iterator[Record]:
        for number, line in enumerate(text.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ConnectorError(f"invalid JSON on line {number} of {self.path}") from exc
            if not isinstance(item, dict):
                raise ConnectorError(f"line {number} of {self.path} is not an object")
            yield item
