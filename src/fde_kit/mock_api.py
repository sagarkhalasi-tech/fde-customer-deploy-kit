"""A tiny fake customer API, so the REST connector can be tried without a real system."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.responses import JSONResponse


def create_mock_api(
    tickets: list[dict[str, Any]],
    *,
    api_key: str | None = None,
    fail_first: int = 0,
) -> FastAPI:
    """Serve ``tickets`` at /api/v1/tickets with paging.

    api_key:    if set, callers must send it in the X-API-Key header.
    fail_first: answer the first N calls with HTTP 503 (to test retries).
    """
    app = FastAPI(title="Mock customer API")
    state = {"calls": 0}

    @app.get("/api/v1/tickets")
    def list_tickets(
        page: int = Query(1, ge=1),
        page_size: int = Query(50, ge=1, le=500),
        x_api_key: str | None = Header(default=None),
    ) -> Any:
        state["calls"] += 1
        if state["calls"] <= fail_first:
            return JSONResponse({"error": "temporarily unavailable"}, status_code=503)
        if api_key is not None and x_api_key != api_key:
            raise HTTPException(status_code=401, detail="bad api key")
        start = (page - 1) * page_size
        chunk = tickets[start : start + page_size]
        has_more = start + page_size < len(tickets)
        return {"data": chunk, "next_page": page + 1 if has_more else None, "total": len(tickets)}

    @app.get("/api/v1/calls")
    def calls() -> dict[str, int]:
        return {"calls": state["calls"]}

    return app


def load_tickets(path: str | Path) -> list[dict[str, Any]]:
    return json.loads(Path(path).read_text(encoding="utf-8"))
