"""FastAPI service that exposes the pipeline, so other systems can start an onboarding run."""

from __future__ import annotations

import logging
import time
import uuid
from collections import OrderedDict
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field

from fde_kit import __version__
from fde_kit.assist import classify_tickets, suggest_mappings, suggestions_to_yaml
from fde_kit.config import Settings, load_base_settings, load_settings
from fde_kit.llm import LLMError, LLMProvider, build_provider
from fde_kit.mock_api import mock_client_for
from fde_kit.models import ConfigError, KitError
from fde_kit.observability import InstrumentedLLM, log_context, metrics
from fde_kit.pipeline import PipelineRun, run_pipeline

MAX_STORED_RUNS = 50
log = logging.getLogger("fde_kit.api")


class RunRequest(BaseModel):
    use_mock_api: bool = Field(False, description="Serve REST sources from the built-in mock API")
    classify: bool | None = Field(None, description="Force ticket classification on or off")


class SuggestRequest(BaseModel):
    entity: str = "customer"
    rows: list[dict[str, Any]] = Field(min_length=1, max_length=200)
    min_confidence: float = 0.5


class ClassifyRequest(BaseModel):
    subject: str = ""
    body: str = ""


def create_app(
    root: str | Path = ".",
    env: str = "dev",
    environ: Mapping[str, str] | None = None,
    llm: LLMProvider | None = None,
) -> FastAPI:
    root = Path(root)
    app = FastAPI(title="FDE customer deploy kit", version=__version__)
    runs: OrderedDict[str, PipelineRun] = OrderedDict()
    started_at = time.monotonic()

    @app.middleware("http")
    async def observe(request: Request, call_next: Any) -> Response:
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
        began = time.perf_counter()
        status = 500
        with log_context(request_id=request_id):
            try:
                response: Response = await call_next(request)
                status = response.status_code
                response.headers["X-Request-ID"] = request_id
                return response
            finally:
                elapsed = time.perf_counter() - began
                route = request.scope.get("route")
                path = getattr(route, "path", "unmatched")  # the template, not the raw URL
                metrics.inc(
                    "fde_http_requests_total", method=request.method, path=path, status=status
                )
                metrics.observe("fde_http_request_duration_seconds", elapsed, path=path)
                if path not in ("/healthz", "/readyz", "/metrics"):
                    log.info(
                        "request",
                        extra={
                            "method": request.method,
                            "path": request.url.path,
                            "status": status,
                            "duration_ms": round(elapsed * 1000, 1),
                        },
                    )

    def settings_for(customer: str) -> Settings:
        try:
            return load_settings(customer, env, root=root, environ=environ)
        except ConfigError as exc:
            status = 404 if "customer folder not found" in str(exc) else 422
            raise HTTPException(status_code=status, detail=str(exc)) from exc

    def provider(settings: Settings) -> LLMProvider:
        try:
            return InstrumentedLLM(llm or build_provider(settings.llm, environ))
        except ConfigError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    def get_run(run_id: str) -> PipelineRun:
        if run_id not in runs:
            raise HTTPException(status_code=404, detail=f"run '{run_id}' not found")
        return runs[run_id]

    @app.get("/healthz")
    def healthz() -> dict[str, Any]:
        """Liveness: the process is up."""
        return {
            "status": "ok",
            "version": __version__,
            "uptime_seconds": round(time.monotonic() - started_at, 1),
        }

    @app.get("/readyz")
    def readyz() -> JSONResponse:
        """Readiness: configs load and the LLM provider can be built."""
        checks = readiness_checks()
        ready = all(c["ok"] for c in checks)
        body = {"status": "ready" if ready else "not_ready", "checks": checks}
        return JSONResponse(body, status_code=200 if ready else 503)

    @app.get("/metrics", response_class=PlainTextResponse)
    def prometheus() -> str:
        metrics.set("fde_uptime_seconds", round(time.monotonic() - started_at, 1))
        return metrics.render()

    def readiness_checks() -> list[dict[str, Any]]:
        folder = root / "customers"
        names = sorted(p.name for p in folder.iterdir() if p.is_dir()) if folder.is_dir() else []
        checks: list[dict[str, Any]] = [
            {"name": "customers_dir", "ok": bool(names), "detail": f"{len(names)} customer(s)"}
        ]
        for name in names:
            try:
                load_settings(name, env, root=root, environ=environ)
                checks.append({"name": f"config:{name}", "ok": True, "detail": "loaded"})
            except ConfigError as exc:
                checks.append({"name": f"config:{name}", "ok": False, "detail": str(exc)[:200]})
        try:
            build_provider(load_base_settings(env, root=root, environ=environ).llm, environ)
            checks.append({"name": "llm", "ok": True, "detail": "provider ready"})
        except ConfigError as exc:
            checks.append({"name": "llm", "ok": False, "detail": str(exc)})
        return checks

    @app.get("/")
    def index() -> dict[str, Any]:
        return {"service": "fde-customer-deploy-kit", "version": __version__, "env": env}

    @app.get("/customers")
    def customers() -> dict[str, list[str]]:
        folder = root / "customers"
        names = sorted(p.name for p in folder.iterdir() if p.is_dir()) if folder.is_dir() else []
        return {"customers": names}

    @app.post("/customers/{customer}/run")
    def start_run(customer: str, request: RunRequest | None = None) -> dict[str, Any]:
        request = request or RunRequest()
        settings = settings_for(customer)
        client = mock_client_for(settings.base_dir / "data") if request.use_mock_api else None
        try:
            run = run_pipeline(
                settings,
                llm=llm,
                http_client=client,
                classify=request.classify,
            )
        except ConfigError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except KitError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        run_id = uuid.uuid4().hex[:12]
        runs[run_id] = run
        while len(runs) > MAX_STORED_RUNS:
            runs.popitem(last=False)
        return {"run_id": run_id, **run.summary()}

    @app.get("/runs/{run_id}")
    def run_summary(run_id: str) -> dict[str, Any]:
        return {"run_id": run_id, **get_run(run_id).summary()}

    @app.get("/runs/{run_id}/report")
    def run_report(run_id: str) -> dict[str, Any]:
        return get_run(run_id).report.to_dict()

    @app.get("/runs/{run_id}/report.md", response_class=PlainTextResponse)
    def run_report_md(run_id: str) -> str:
        return get_run(run_id).report.to_markdown()

    @app.get("/runs/{run_id}/records/{entity}")
    def run_records(
        run_id: str,
        entity: str,
        status: str = Query("clean", pattern="^(clean|rejected)$"),
        limit: int = Query(20, ge=1, le=500),
    ) -> dict[str, Any]:
        run = get_run(run_id)
        if status == "clean":
            rows: list[Any] = run.clean.get(entity, [])[:limit]
        else:
            rows = [
                {"row": r.row, "record": r.record, "problems": [i.message for i in r.issues]}
                for r in run.rejected.get(entity, [])[:limit]
            ]
        return {"entity": entity, "status": status, "count": len(rows), "records": rows}

    @app.post("/assist/suggest-mapping")
    def assist_suggest(request: SuggestRequest) -> dict[str, Any]:
        try:
            suggestions = suggest_mappings(
                provider(settings_for_default()), request.entity, request.rows
            )
        except LLMError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except KitError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {
            "suggestions": [s.__dict__ for s in suggestions],
            "draft_yaml": suggestions_to_yaml(
                request.entity, suggestions, min_confidence=request.min_confidence
            ),
        }

    @app.post("/assist/classify-ticket")
    def assist_classify(request: ClassifyRequest) -> dict[str, Any]:
        ticket = {"ticket_id": "adhoc", "subject": request.subject, "body": request.body}
        (result,) = classify_tickets(provider(settings_for_default()), [ticket])
        return {
            "category": result.category,
            "confidence": result.confidence,
            "origin": result.origin,
        }

    def settings_for_default() -> Settings:
        return load_base_settings(env, root=root, environ=environ)

    return app
