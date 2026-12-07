"""Observability: structured logs, metrics and a log context.

- Logs are JSON lines, one event per line, easy to search in any log tool.
- Metrics are simple counters and histograms, shown in Prometheus text format at /metrics.
- A log context adds fields (request_id, customer) to every log line inside a block.
"""

from __future__ import annotations

import json
import logging
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import IO, Any

from fde_kit.llm import LLMProvider

LOGGER_NAME = "fde_kit"
_HANDLER_MARK = "_fde_kit_handler"
_STANDARD_ATTRS = set(vars(logging.LogRecord("x", 0, "x", 0, "x", None, None))) | {
    "message",
    "asctime",
    "taskName",
}

_context: ContextVar[dict[str, Any] | None] = ContextVar("fde_log_context", default=None)


@contextmanager
def log_context(**fields: Any) -> Iterator[None]:
    """Add fields to every log line written inside this block."""
    token = _context.set({**(_context.get() or {}), **fields})
    try:
        yield
    finally:
        _context.reset(token)


def current_context() -> dict[str, Any]:
    return dict(_context.get() or {})


# ---------- logging ----------


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        data: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        data.update(_context.get() or {})
        data.update({k: v for k, v in record.__dict__.items() if k not in _STANDARD_ATTRS})
        if record.exc_info:
            data["exception"] = self.formatException(record.exc_info)
        return json.dumps(data, default=str, ensure_ascii=False)


class TextFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        extras = {**(_context.get() or {})}
        extras.update({k: v for k, v in record.__dict__.items() if k not in _STANDARD_ATTRS})
        tail = " ".join(f"{k}={v}" for k, v in extras.items())
        line = f"{record.levelname:<7} {record.name}: {record.getMessage()}"
        return f"{line}  {tail}" if tail else line


def configure_logging(
    level: str = "INFO", fmt: str = "json", stream: IO[str] | None = None
) -> logging.Logger:
    """Set up the 'fde_kit' logger. Safe to call many times (the old handler is replaced)."""
    logger = logging.getLogger(LOGGER_NAME)
    for old in [h for h in logger.handlers if getattr(h, _HANDLER_MARK, False)]:
        logger.removeHandler(old)
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setFormatter(JsonFormatter() if fmt == "json" else TextFormatter())
    setattr(handler, _HANDLER_MARK, True)
    logger.addHandler(handler)
    logger.setLevel(level.upper())
    logger.propagate = False
    return logger


# ---------- metrics ----------

BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)
Labels = tuple[tuple[str, str], ...]

HELP = {
    "fde_runs_total": "Pipeline runs by customer and result",
    "fde_run_duration_seconds": "Pipeline run time in seconds",
    "fde_rows_total": "Rows seen by customer, entity and status (clean or rejected)",
    "fde_http_requests_total": "HTTP requests by method, path and status",
    "fde_http_request_duration_seconds": "HTTP request time in seconds",
    "fde_llm_calls_total": "LLM calls by provider and outcome",
    "fde_llm_call_duration_seconds": "LLM call time in seconds",
    "fde_uptime_seconds": "Seconds since the service started",
}


def _labels(labels: dict[str, Any]) -> Labels:
    return tuple(sorted((k, str(v)) for k, v in labels.items()))


def _fmt_labels(labels: Labels, extra: tuple[str, str] | None = None) -> str:
    pairs = list(labels) + ([extra] if extra else [])
    if not pairs:
        return ""
    body = ",".join(
        '{}="{}"'.format(k, v.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n"))
        for k, v in pairs
    )
    return "{" + body + "}"


class Metrics:
    """A tiny, thread-safe metrics registry."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: dict[str, dict[Labels, float]] = {}
        self._gauges: dict[str, dict[Labels, float]] = {}
        self._hists: dict[str, dict[Labels, list[float]]] = {}  # [bucket counts..., sum, count]

    def inc(self, name: str, value: float = 1.0, **labels: Any) -> None:
        with self._lock:
            series = self._counters.setdefault(name, {})
            key = _labels(labels)
            series[key] = series.get(key, 0.0) + value

    def set(self, name: str, value: float, **labels: Any) -> None:
        with self._lock:
            self._gauges.setdefault(name, {})[_labels(labels)] = value

    def observe(self, name: str, value: float, **labels: Any) -> None:
        with self._lock:
            series = self._hists.setdefault(name, {})
            data = series.setdefault(_labels(labels), [0.0] * (len(BUCKETS) + 2))
            for i, bound in enumerate(BUCKETS):
                if value <= bound:
                    data[i] += 1
            data[-2] += value
            data[-1] += 1

    def get(self, name: str, **labels: Any) -> float:
        with self._lock:
            store = self._counters.get(name) or self._gauges.get(name) or {}
            return store.get(_labels(labels), 0.0)

    def count(self, name: str, **labels: Any) -> float:
        """Number of observations in a histogram series."""
        with self._lock:
            data = self._hists.get(name, {}).get(_labels(labels))
            return data[-1] if data else 0.0

    def reset(self) -> None:
        with self._lock:
            self._counters.clear()
            self._gauges.clear()
            self._hists.clear()

    def render(self) -> str:
        """Prometheus text format."""
        lines: list[str] = []
        with self._lock:
            for kind, store in (("counter", self._counters), ("gauge", self._gauges)):
                for name in sorted(store):
                    lines += [f"# HELP {name} {HELP.get(name, name)}", f"# TYPE {name} {kind}"]
                    for labels, value in sorted(store[name].items()):
                        lines.append(f"{name}{_fmt_labels(labels)} {value:g}")
            for name in sorted(self._hists):
                lines += [f"# HELP {name} {HELP.get(name, name)}", f"# TYPE {name} histogram"]
                for labels, data in sorted(self._hists[name].items()):
                    for bound, hits in zip(BUCKETS, data, strict=False):
                        lines.append(
                            f"{name}_bucket{_fmt_labels(labels, ('le', f'{bound:g}'))} {hits:g}"
                        )
                    lines.append(f"{name}_bucket{_fmt_labels(labels, ('le', '+Inf'))} {data[-1]:g}")
                    lines.append(f"{name}_sum{_fmt_labels(labels)} {data[-2]:.6f}")
                    lines.append(f"{name}_count{_fmt_labels(labels)} {data[-1]:g}")
        return "\n".join(lines) + "\n"


metrics = Metrics()  # the default registry used by the whole service


# ---------- LLM wrapper ----------


class InstrumentedLLM:
    """Wrap any LLM provider: count calls, time them, log failures."""

    def __init__(self, inner: LLMProvider, registry: Metrics | None = None) -> None:
        self.inner = inner
        self.name = inner.name
        self.registry = registry or metrics
        self.log = logging.getLogger("fde_kit.llm")

    def complete(self, system: str, prompt: str) -> str:
        started = time.perf_counter()
        outcome = "ok"
        try:
            return self.inner.complete(system, prompt)
        except Exception as exc:
            outcome = "error"
            self.log.warning("llm call failed", extra={"provider": self.name, "error": str(exc)})
            raise
        finally:
            elapsed = time.perf_counter() - started
            self.registry.inc("fde_llm_calls_total", provider=self.name, outcome=outcome)
            self.registry.observe("fde_llm_call_duration_seconds", elapsed, provider=self.name)
