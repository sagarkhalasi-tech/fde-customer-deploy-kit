import io
import json
import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fde_kit.api import create_app
from fde_kit.config import load_settings
from fde_kit.llm import LLMError
from fde_kit.observability import (
    InstrumentedLLM,
    JsonFormatter,
    Metrics,
    configure_logging,
    current_context,
    log_context,
    metrics,
)
from fde_kit.pipeline import run_pipeline

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def clean_state():
    metrics.reset()
    yield
    logger = logging.getLogger("fde_kit")
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
    logger.propagate = True
    logger.setLevel(logging.NOTSET)


def capture(level="INFO", fmt="json"):
    stream = io.StringIO()
    configure_logging(level, fmt, stream)
    return stream


def lines(stream):
    return [json.loads(x) for x in stream.getvalue().splitlines()]


# ---------- logs ----------
def test_json_logs_have_fixed_fields_extras_and_context():
    stream = capture()
    with log_context(request_id="r1"):
        logging.getLogger("fde_kit.test").info("hello", extra={"rows": 3})
    (line,) = lines(stream)
    assert line["message"] == "hello" and line["level"] == "INFO"
    assert line["logger"] == "fde_kit.test"
    assert line["rows"] == 3 and line["request_id"] == "r1"
    assert line["ts"].endswith("+00:00")


def test_exceptions_are_logged_in_one_json_line():
    stream = capture()
    try:
        raise ValueError("boom")
    except ValueError:
        logging.getLogger("fde_kit.test").exception("failed")
    (line,) = lines(stream)
    assert "ValueError: boom" in line["exception"]


def test_context_is_nested_and_restored():
    with log_context(a=1):
        with log_context(b=2):
            assert current_context() == {"a": 1, "b": 2}
        assert current_context() == {"a": 1}
    assert current_context() == {}


def test_configure_logging_is_idempotent_and_respects_level():
    capture()
    stream = capture("WARNING")
    log = logging.getLogger("fde_kit.test")
    log.info("hidden")
    log.warning("shown")
    assert [x["message"] for x in lines(stream)] == ["shown"]
    assert len(logging.getLogger("fde_kit").handlers) == 1


def test_text_format():
    stream = capture(fmt="text")
    with log_context(customer="acme"):
        logging.getLogger("fde_kit.test").info("hello", extra={"rows": 2})
    out = stream.getvalue()
    assert "INFO" in out and "hello" in out and "customer=acme" in out and "rows=2" in out


def test_formatter_handles_unserialisable_values():
    record = logging.LogRecord("n", logging.INFO, "f", 1, "m", None, None)
    record.thing = object()
    assert "object" in json.loads(JsonFormatter().format(record))["thing"]


# ---------- metrics ----------
def test_counter_gauge_and_labels():
    m = Metrics()
    m.inc("c", a="x")
    m.inc("c", 2, a="x")
    m.inc("c", a="y")
    m.set("g", 5)
    assert m.get("c", a="x") == 3 and m.get("c", a="y") == 1 and m.get("g") == 5
    assert m.get("missing") == 0


def test_histogram_buckets_are_cumulative():
    m = Metrics()
    for value in (0.001, 0.2, 20):
        m.observe("fde_run_duration_seconds", value, customer="a")
    text = m.render()
    assert 'fde_run_duration_seconds_bucket{customer="a",le="0.005"} 1' in text
    assert 'fde_run_duration_seconds_bucket{customer="a",le="0.25"} 2' in text
    assert 'fde_run_duration_seconds_bucket{customer="a",le="+Inf"} 3' in text
    assert 'fde_run_duration_seconds_count{customer="a"} 3' in text
    assert m.count("fde_run_duration_seconds", customer="a") == 3


def test_render_format_and_label_escaping():
    m = Metrics()
    m.inc("fde_runs_total", customer='we"ird')
    text = m.render()
    assert "# HELP fde_runs_total Pipeline runs by customer and result" in text
    assert "# TYPE fde_runs_total counter" in text
    assert 'fde_runs_total{customer="we\\"ird"} 1' in text
    m.reset()
    assert m.render().strip() == ""


# ---------- LLM wrapper ----------
class Boom:
    name = "boom"

    def complete(self, system, prompt):
        raise LLMError("nope")


def test_instrumented_llm_counts_success_and_failure():
    stream = capture()
    reg = Metrics()
    good = InstrumentedLLM(type("G", (), {"name": "g", "complete": lambda s, a, b: "hi"})(), reg)
    assert good.complete("s", "p") == "hi"
    bad = InstrumentedLLM(Boom(), reg)
    with pytest.raises(LLMError):
        bad.complete("s", "p")
    assert reg.get("fde_llm_calls_total", provider="g", outcome="ok") == 1
    assert reg.get("fde_llm_calls_total", provider="boom", outcome="error") == 1
    assert reg.count("fde_llm_call_duration_seconds", provider="boom") == 1
    assert lines(stream)[0]["message"] == "llm call failed"


# ---------- pipeline ----------
def test_pipeline_logs_and_metrics():
    stream = capture()
    run_pipeline(load_settings("acme-retail", root=ROOT, environ={}))
    events = lines(stream)
    assert [e["message"] for e in events][0] == "pipeline started"
    assert events[-1]["message"] == "pipeline finished" and events[-1]["passed"] is True
    assert all(e["customer"] == "acme-retail" for e in events)
    assert metrics.get("fde_runs_total", customer="acme-retail", result="passed") == 1
    assert (
        metrics.get("fde_rows_total", customer="acme-retail", entity="customer", status="clean")
        == 8
    )
    assert (
        metrics.get("fde_rows_total", customer="acme-retail", entity="customer", status="rejected")
        == 5
    )
    assert metrics.get("fde_llm_calls_total", provider="mock-llm", outcome="ok") == 9


# ---------- API ----------
@pytest.fixture()
def client():
    return TestClient(create_app(ROOT, environ={}))


def test_healthz(client):
    body = client.get("/healthz").json()
    assert body["status"] == "ok" and body["uptime_seconds"] >= 0


def test_readyz_ok(client):
    response = client.get("/readyz")
    body = response.json()
    assert response.status_code == 200 and body["status"] == "ready"
    assert {c["name"] for c in body["checks"]} >= {"customers_dir", "config:acme-retail", "llm"}


def test_readyz_fails_without_customers(tmp_path):
    response = TestClient(create_app(tmp_path, environ={})).get("/readyz")
    assert response.status_code == 503 and response.json()["status"] == "not_ready"


def test_readyz_fails_when_real_llm_has_no_key():
    app = create_app(ROOT, environ={"FDE_LLM__PROVIDER": "openai"})
    body = TestClient(app).get("/readyz").json()
    assert body["status"] == "not_ready"
    assert [c for c in body["checks"] if c["name"] == "llm"][0]["ok"] is False


def test_readyz_reports_a_broken_customer_config(tmp_path):
    (tmp_path / "customers/bad").mkdir(parents=True)
    (tmp_path / "customers/bad/customer.yaml").write_text("sources: [")
    body = TestClient(create_app(tmp_path, environ={})).get("/readyz").json()
    broken = [c for c in body["checks"] if c["name"] == "config:bad"][0]
    assert broken["ok"] is False and "bad YAML" in broken["detail"]


def test_request_id_header_and_access_log(client):
    stream = capture()
    response = client.get("/customers", headers={"X-Request-ID": "abc123"})
    assert response.headers["x-request-id"] == "abc123"
    assert client.get("/customers").headers["x-request-id"]  # generated when missing
    first = lines(stream)[0]
    assert first["message"] == "request" and first["request_id"] == "abc123"
    assert first["path"] == "/customers" and first["status"] == 200


def test_probe_calls_are_not_logged(client):
    stream = capture()
    client.get("/healthz")
    client.get("/readyz")
    client.get("/metrics")
    assert stream.getvalue() == ""


def test_metrics_endpoint_after_traffic(client):
    client.get("/customers")
    client.post("/customers/acme-retail/run")
    client.get("/runs/nope")
    text = client.get("/metrics")
    assert text.status_code == 200
    body = text.text
    assert 'fde_http_requests_total{method="GET",path="/customers",status="200"} 1' in body
    assert 'path="/runs/{run_id}",status="404"' in body  # route template, not the raw URL
    assert 'fde_runs_total{customer="acme-retail",result="passed"} 1' in body
    assert "fde_uptime_seconds" in body


def test_run_logs_share_the_request_id(client):
    stream = capture()
    client.post("/customers/acme-retail/run", headers={"X-Request-ID": "rid-9"})
    events = lines(stream)
    assert {e["request_id"] for e in events} == {"rid-9"}
    assert "pipeline finished" in [e["message"] for e in events]
