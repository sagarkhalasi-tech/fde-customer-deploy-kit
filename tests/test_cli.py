import json
from pathlib import Path

import pytest

from fde_kit.cli import main

ROOT = str(Path(__file__).resolve().parent.parent)


def cli(*args):
    return main(["--root", ROOT, *args])


def test_customers_lists_folders(capsys):
    assert cli("customers") == 0
    assert capsys.readouterr().out.split() == ["acme-retail", "globex-telecom"]


def test_run_writes_reports(tmp_path, capsys):
    assert cli("run", "acme-retail", "--out", str(tmp_path)) == 0
    out = capsys.readouterr().out
    assert "result: PASSED" in out and "crm-customers" in out
    assert json.loads((tmp_path / "run_summary.json").read_text())["customer"] == "acme-retail"


def test_run_with_mock_api(tmp_path, capsys):
    assert cli("run", "globex-telecom", "--use-mock-api", "--out", str(tmp_path)) == 0
    assert "support-api" in capsys.readouterr().out


def test_strict_returns_failure_code(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("FDE_QUALITY__MAX_ERROR_RATE", "0.01")
    assert cli("run", "acme-retail", "--out", str(tmp_path)) == 0
    assert cli("run", "acme-retail", "--strict", "--out", str(tmp_path)) == 1
    assert "result: FAILED" in capsys.readouterr().out


def test_unknown_customer_gives_clean_error(capsys):
    assert cli("run", "nobody") == 2
    assert "customer folder not found" in capsys.readouterr().err


def test_suggest_mapping_prints_yaml(capsys):
    sample = f"{ROOT}/customers/acme-retail/data/customers.csv"
    assert cli("suggest-mapping", sample) == 0
    captured = capsys.readouterr()
    assert "entity: customer" in captured.out and "source: E-mail" in captured.out
    assert "confidence" in captured.err


def test_suggest_mapping_for_json_ticket_file(capsys):
    sample = f"{ROOT}/customers/acme-retail/data/tickets.json"
    assert cli("suggest-mapping", sample, "--entity", "ticket", "--records-key", "tickets") == 0
    assert "source: TicketNo" in capsys.readouterr().out


def test_no_command_prints_help(capsys):
    assert main([]) == 0
    assert "usage" in capsys.readouterr().out


def test_version(capsys):
    with pytest.raises(SystemExit):
        main(["--version"])
    assert "fde-kit" in capsys.readouterr().out
