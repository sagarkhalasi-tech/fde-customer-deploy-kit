"""REST connector with paging, an API key header and simple retries."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from typing import Any

import httpx

from fde_kit.models import ConnectorError, Record

RETRY_STATUS = {429, 500, 502, 503, 504}


class RestConnector:
    """Read a paged JSON API.

    Expected response: {"data": [...], "next_page": 2}  (next_page is null on the last page).
    Names of these keys can be changed with ``records_key`` and ``next_key``.
    """

    def __init__(
        self,
        url: str,
        name: str = "rest",
        *,
        client: httpx.Client | None = None,
        headers: dict[str, str] | None = None,
        records_key: str = "data",
        next_key: str = "next_page",
        page_size: int = 50,
        max_pages: int = 100,
        retries: int = 3,
        backoff_seconds: float = 0.5,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.url = url
        self.name = name
        self.client = client
        self.headers = headers or {}
        self.records_key = records_key
        self.next_key = next_key
        self.page_size = page_size
        self.max_pages = max_pages
        self.retries = retries
        self.backoff_seconds = backoff_seconds
        self.sleep = sleep

    def read(self) -> Iterator[Record]:
        client = self.client or httpx.Client(timeout=10.0)
        try:
            page: int | None = 1
            fetched = 0
            while page is not None:
                if fetched >= self.max_pages:
                    raise ConnectorError(f"too many pages (limit {self.max_pages}) from {self.url}")
                payload = self._get_page(client, page)
                fetched += 1
                records = payload.get(self.records_key)
                if not isinstance(records, list):
                    raise ConnectorError(f"response has no list under '{self.records_key}'")
                yield from records
                page = payload.get(self.next_key)
        finally:
            if self.client is None:
                client.close()

    def _get_page(self, client: httpx.Client, page: int) -> dict[str, Any]:
        params = {"page": page, "page_size": self.page_size}
        last_error = "unknown error"
        for attempt in range(self.retries + 1):
            try:
                response = client.get(self.url, params=params, headers=self.headers)
            except httpx.TransportError as exc:
                last_error = f"network error: {exc}"
            else:
                if response.status_code == 200:
                    try:
                        return dict(response.json())
                    except ValueError as exc:
                        raise ConnectorError(f"{self.url} did not return JSON") from exc
                if response.status_code not in RETRY_STATUS:
                    raise ConnectorError(
                        f"{self.url} returned HTTP {response.status_code} (not retried)"
                    )
                last_error = f"HTTP {response.status_code}"
            if attempt < self.retries:
                self.sleep(self.backoff_seconds * (2**attempt))
        raise ConnectorError(
            f"giving up on {self.url} after {self.retries + 1} tries: {last_error}"
        )
