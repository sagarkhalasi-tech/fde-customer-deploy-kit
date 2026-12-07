import json
from pathlib import Path

import pytest

from fde_kit.config import load_settings
from fde_kit.mock_api import create_mock_api, in_process_client, load_tickets, mock_client_for
from fde_kit.pipeline import run_pipeline

ROOT = Path(__file__).resolve().parent.parent


def settings(name="acme-retail", environ=None):
    return load_settings(name, root=ROOT, environ=environ or {})


def test_acme_pipeline_end_to_end():
    run = run_pipeline(settings())
    assert run.passed
    assert [(s.entity, s.rows, s.clean, s.rejected) for s in run.sources] == [
        ("customer", 13, 8, 5),
        ("ticket", 10, 9, 1),
    ]
    assert len(run.clean["customer"]) == 8
    assert {t["category"] for t in run.clean["ticket"]} == {
        "billing",
        "technical",
        "account",
        "shipping",
        "other",
    }
    assert run.llm_provider == "mock-llm"
    assert run.summary()["classification"]["origins"] == {"llm": 9}


def test_globex_pipeline_with_in_process_rest_api():
    cfg = settings("globex-telecom")
    run = run_pipeline(cfg, http_client=mock_client_for(cfg.base_dir / "data"))
    assert run.passed
    assert run.summary()["totals"] == {"rows": 22, "clean": 20, "rejected": 2}
    assert len(run.clean["ticket"]) == 12


def test_quarantined_customer_does_not_break_ticket_links():
    cfg = settings("globex-telecom")
    run = run_pipeline(cfg, http_client=mock_client_for(cfg.base_dir / "data"))
    ticket_report = next(r for r in run.report.results if r.entity == "ticket")
    assert all(c.passed for c in ticket_report.checks)  # tickets of rejected customers still link


def test_broken_reference_fails_the_run(tmp_path):
    cfg = settings("globex-telecom")
    tickets = load_tickets(cfg.base_dir / "data" / "api_tickets.json")
    tickets[0]["customer_id"] = 99999
    client = in_process_client(create_mock_api(tickets))
    run = run_pipeline(cfg, http_client=client)
    assert not run.passed
    assert any("reference" in reason for reason in run.summary()["reasons"])


def test_failing_source_is_reported_not_raised():
    cfg = settings("globex-telecom")
    tickets = load_tickets(cfg.base_dir / "data" / "api_tickets.json")
    client = in_process_client(create_mock_api(tickets, api_key="needed"))  # we send no key: 401
    run = run_pipeline(cfg, http_client=client)
    assert not run.passed
    assert run.sources[1].error and "HTTP 401" in run.sources[1].error
    assert run.sources[0].error is None  # the other source still ran


def test_missing_mapping_file_is_a_source_error():
    cfg = settings()
    cfg.sources[0].mapping = "mappings/ghost.yaml"
    run = run_pipeline(cfg)
    assert "mapping file not found" in run.sources[0].error
    assert run.sources[1].error is None


def test_classification_can_be_switched_off():
    run = run_pipeline(settings(), classify=False)
    assert run.classifications == []
    assert all(t["category"] is None for t in run.clean["ticket"])
    run = run_pipeline(settings(environ={"FDE_LLM__ENABLED": "false"}))
    assert run.llm_provider is None


def test_strict_gate_fails_when_error_rate_is_high():
    cfg = settings()
    cfg.quality.max_error_rate = 0.02
    run = run_pipeline(cfg)
    assert not run.passed
    assert "above the limit" in run.summary()["reasons"][0]


def test_write_outputs(tmp_path):
    run = run_pipeline(settings())
    out = run.write(tmp_path / "out")
    names = {p.name for p in out.iterdir()}
    assert names == {
        "clean_customer.jsonl",
        "clean_ticket.jsonl",
        "rejected_customer.jsonl",
        "rejected_ticket.jsonl",
        "quality_report.json",
        "quality_report.md",
        "run_summary.json",
    }
    rejected = [json.loads(x) for x in (out / "rejected_customer.jsonl").read_text().splitlines()]
    assert len(rejected) == 5 and rejected[0]["problems"]
    assert json.loads((out / "run_summary.json").read_text())["passed"] is True


def test_mock_client_needs_data(tmp_path):
    with pytest.raises(FileNotFoundError):
        mock_client_for(tmp_path)
