"""The onboarding pipeline: read -> map -> validate -> (LLM) classify -> report."""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from fde_kit.assist import Classification, apply_categories, classify_tickets
from fde_kit.config import Settings
from fde_kit.connectors import build_connector, read_all
from fde_kit.llm import LLMProvider, build_provider
from fde_kit.mapping import load_mapping
from fde_kit.models import KitError, Record, get_entity
from fde_kit.observability import InstrumentedLLM, log_context, metrics
from fde_kit.quality import RejectedRow, load_contract, validate_entity
from fde_kit.report import QualityReport

log = logging.getLogger("fde_kit.pipeline")


@dataclass
class SourceStatus:
    name: str
    entity: str
    rows: int = 0
    clean: int = 0
    rejected: int = 0
    mapping_issues: int = 0
    error: str | None = None


@dataclass
class PipelineRun:
    customer: str
    env: str
    report: QualityReport
    sources: list[SourceStatus] = field(default_factory=list)
    clean: dict[str, list[Record]] = field(default_factory=dict)
    rejected: dict[str, list[RejectedRow]] = field(default_factory=dict)
    classifications: list[Classification] = field(default_factory=list)
    llm_provider: str | None = None
    duration_seconds: float = 0.0

    @property
    def source_errors(self) -> list[str]:
        return [f"{s.name}: {s.error}" for s in self.sources if s.error]

    @property
    def passed(self) -> bool:
        return self.report.passed and not self.source_errors

    def summary(self) -> dict[str, Any]:
        origins: dict[str, int] = {}
        for c in self.classifications:
            origins[c.origin] = origins.get(c.origin, 0) + 1
        return {
            "customer": self.customer,
            "env": self.env,
            "passed": self.passed,
            "duration_ms": round(self.duration_seconds * 1000, 1),
            "reasons": self.report.reasons() + self.source_errors,
            "totals": {
                "rows": sum(s.rows for s in self.sources),
                "clean": sum(s.clean for s in self.sources),
                "rejected": sum(s.rejected for s in self.sources),
            },
            "sources": [s.__dict__ for s in self.sources],
            "classification": {"provider": self.llm_provider, "origins": origins},
        }

    def write(self, directory: str | Path) -> Path:
        """Write clean rows, quarantined rows, the quality report and a summary."""
        out = Path(directory)
        out.mkdir(parents=True, exist_ok=True)
        self.report.write(out)
        for entity, rows in self.clean.items():
            _write_jsonl(out / f"clean_{entity}.jsonl", rows)
        for entity, bad in self.rejected.items():
            _write_jsonl(
                out / f"rejected_{entity}.jsonl",
                [
                    {"row": r.row, "record": r.record, "problems": [i.message for i in r.issues]}
                    for r in bad
                ],
            )
        (out / "run_summary.json").write_text(
            json.dumps(self.summary(), indent=2), encoding="utf-8"
        )
        return out


def _write_jsonl(path: Path, rows: list[Any]) -> None:
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8"
    )


def _run(
    settings: Settings,
    *,
    llm: LLMProvider | None = None,
    http_client: httpx.Client | None = None,
    classify: bool | None = None,
) -> PipelineRun:
    started = time.perf_counter()
    contract = load_contract(
        settings.resolve(settings.quality.contract) if settings.quality.contract else None
    )
    report = QualityReport(settings.customer, settings.quality.max_error_rate)
    run = PipelineRun(settings.customer, settings.env, report)
    reference_keys: dict[str, set[str]] = {}
    log.info("pipeline started", extra={"sources": len(settings.sources)})

    # customers first, so tickets can be checked against them
    ordered = sorted(settings.sources, key=lambda s: 0 if s.entity == "customer" else 1)
    for source in ordered:
        status = SourceStatus(source.name, source.entity)
        run.sources.append(status)
        try:
            mapping = load_mapping(settings.resolve(source.mapping))
            raw_rows = read_all(build_connector(source, settings, http_client))
        except KitError as exc:
            status.error = str(exc)
            log.error("source failed", extra={"source": source.name, "error": str(exc)})
            continue
        results = mapping.apply_all(raw_rows)
        status.rows = len(results)
        status.mapping_issues = sum(len(r.issues) for r in results)
        validation = validate_entity(
            source.entity,
            [r.record for r in results],
            contract,
            source=source.name,
            reference_keys=reference_keys,
        )
        status.clean, status.rejected = len(validation.clean), len(validation.rejected)
        report.results.append(validation)
        key = get_entity(source.entity).key
        # A link is only broken if the target is missing. A quarantined customer still exists.
        mapped_keys = (r.record.get(key) for r in results)
        reference_keys.setdefault(source.entity, set()).update(str(k) for k in mapped_keys if k)
        run.clean.setdefault(source.entity, []).extend(validation.clean)
        run.rejected.setdefault(source.entity, []).extend(validation.rejected)
        log.info(
            "source done",
            extra={"source": source.name, "rows": status.rows, "rejected": status.rejected},
        )

    _classify(run, settings, llm, classify)
    run.duration_seconds = time.perf_counter() - started
    _record_metrics(run)
    log.info(
        "pipeline finished",
        extra={"passed": run.passed, "seconds": round(run.duration_seconds, 3)},
    )
    return run


def _classify(run: PipelineRun, settings: Settings, llm: LLMProvider | None, force: bool | None):
    enabled = settings.llm.enabled if force is None else force
    tickets = run.clean.get("ticket")
    if not enabled or not tickets:
        return
    provider = InstrumentedLLM(llm or build_provider(settings.llm))
    run.llm_provider = provider.name
    run.classifications = classify_tickets(provider, tickets)
    run.clean["ticket"] = apply_categories(tickets, run.classifications)


def run_pipeline(
    settings: Settings,
    *,
    llm: LLMProvider | None = None,
    http_client: httpx.Client | None = None,
    classify: bool | None = None,
) -> PipelineRun:
    """Run the full onboarding flow for one customer.

    llm:         override the provider (tests); default is built from settings.llm
    http_client: override the HTTP client for REST sources (tests, in-process mock API)
    classify:    force ticket classification on/off; default follows settings.llm.enabled
    """
    with log_context(customer=settings.customer, env=settings.env):
        return _run(settings, llm=llm, http_client=http_client, classify=classify)


def _record_metrics(run: PipelineRun) -> None:
    result = "passed" if run.passed else "failed"
    metrics.inc("fde_runs_total", customer=run.customer, result=result)
    metrics.observe("fde_run_duration_seconds", run.duration_seconds, customer=run.customer)
    for source in run.sources:
        for status, count in (("clean", source.clean), ("rejected", source.rejected)):
            metrics.inc(
                "fde_rows_total", count, customer=run.customer, entity=source.entity, status=status
            )
