import json
from pathlib import Path

import pytest

from fde_kit.config import load_settings
from fde_kit.connectors import build_connector, read_all
from fde_kit.mapping import load_mapping
from fde_kit.models import ConfigError, get_entity
from fde_kit.quality import (
    Contract,
    EntityContract,
    RuleSpec,
    check_type,
    load_contract,
    validate_entity,
)
from fde_kit.report import QualityReport

ROOT = Path(__file__).resolve().parent.parent


def customer(**over):
    base = {
        "customer_id": "C1",
        "full_name": "Ann Lee",
        "email": "ann@example.com",
        "phone": None,
        "country": "US",
        "signup_date": "2024-01-02",
        "status": "active",
        "lifetime_value": 10.0,
    }
    return {**base, **over}


def contract(**rules):
    return Contract(entities={"customer": EntityContract(**rules)})


def rules_of(result):
    return {(i.row, i.field, i.rule) for i in result.issues}


# ---------- built-in checks ----------
def test_clean_data_passes():
    result = validate_entity("customer", [customer(), customer(customer_id="C2", email="b@x.io")])
    assert result.total == 2 and len(result.clean) == 2 and not result.rejected
    assert result.error_rate == 0


def test_required_type_and_enum_errors():
    rows = [
        customer(customer_id=""),
        customer(customer_id="C2", email="bad"),
        customer(customer_id="C3", status="pending"),
        customer(customer_id="C4", signup_date="31/12/2024"),
        customer(customer_id="C5", lifetime_value="ten"),
    ]
    result = validate_entity("customer", rows)
    assert rules_of(result) == {
        (1, "customer_id", "required"),
        (2, "email", "type"),
        (3, "status", "type"),
        (4, "signup_date", "type"),
        (5, "lifetime_value", "type"),
    }
    assert len(result.rejected) == 5 and result.clean == []


def test_duplicate_key_flags_second_row_only():
    result = validate_entity("customer", [customer(), customer(email="other@x.io")])
    assert rules_of(result) == {(2, "customer_id", "unique")}
    assert len(result.clean) == 1


def test_check_type_variants():
    ticket = get_entity("ticket")
    assert check_type(ticket.get("subject"), 5).startswith("expected text")
    assert check_type(get_entity("customer").get("lifetime_value"), True)
    from fde_kit.models import FieldSpec

    assert check_type(FieldSpec("n", "integer"), 1.5)
    assert check_type(FieldSpec("n", "integer"), 2) is None
    assert check_type(FieldSpec("b", "bool"), "yes")
    assert check_type(FieldSpec("b", "bool"), True) is None


# ---------- contract rules ----------
def test_contract_rules():
    c = contract(
        rules=[
            RuleSpec(field="lifetime_value", min=0),
            RuleSpec(field="lifetime_value", max=1000),
            RuleSpec(field="country", regex="^[A-Z]{2}$"),
            RuleSpec(field="status", **{"in": ["active"]}),
            RuleSpec(field="full_name", min_length=3),
            RuleSpec(field="full_name", max_length=5),
            RuleSpec(field="signup_date", not_future=True),
        ]
    )
    rows = [
        customer(lifetime_value=-1),
        customer(customer_id="C2", email="2@x.io", lifetime_value=5000),
        customer(customer_id="C3", email="3@x.io", country="usa"),
        customer(customer_id="C4", email="4@x.io", status="inactive"),
        customer(customer_id="C5", email="5@x.io", full_name="Al"),
        customer(customer_id="C6", email="6@x.io", full_name="Alexander"),
        customer(customer_id="C7", email="7@x.io", signup_date="2999-01-01"),
    ]
    got = rules_of(validate_entity("customer", rows, c))
    assert (1, "lifetime_value", "contract:min") in got
    assert (2, "lifetime_value", "contract:max") in got
    assert (3, "country", "contract:regex") in got
    assert (4, "status", "contract:one_of") in got
    assert (5, "full_name", "contract:min_length") in got
    assert (6, "full_name", "contract:max_length") in got
    assert (7, "signup_date", "contract:not_future") in got


def test_warning_does_not_reject_row():
    c = contract(rules=[RuleSpec(field="lifetime_value", min=100, severity="warning")])
    result = validate_entity("customer", [customer()], c)
    assert len(result.issues) == 1 and result.issues[0].severity == "warning"
    assert len(result.clean) == 1 and not result.rejected


def test_dataset_level_checks():
    c = contract(min_rows=3, unique=["email"], max_null_rate={"phone": 0.5})
    rows = [customer(), customer(customer_id="C2"), customer(customer_id="C3", email="z@x.io")]
    result = validate_entity("customer", rows, c)
    checks = {x.name: x.passed for x in result.checks}
    assert checks == {"min_rows": True, "unique:email": False, "null_rate:phone": False}
    assert not result.checks_passed
    assert result.checks[1].blocking is False  # unique rows are rejected, not blocking


def test_reference_check():
    ticket = {
        "ticket_id": "T1",
        "customer_id": "C9",
        "subject": "Help me",
        "body": None,
        "created_at": None,
        "priority": "low",
        "category": None,
    }
    c = Contract.model_validate(
        {"entities": {"ticket": {"references": [{"field": "customer_id", "entity": "customer"}]}}}
    )
    bad = validate_entity("ticket", [ticket], c, reference_keys={"customer": {"C1"}})
    assert rules_of(bad) == {(1, "customer_id", "reference")}
    assert not bad.checks_passed
    ok = validate_entity("ticket", [ticket], c, reference_keys={"customer": {"C9"}})
    assert ok.checks_passed
    skipped = validate_entity("ticket", [ticket], c)
    assert "skipped" in skipped.checks[0].detail


# ---------- contract file ----------
def test_load_contract_validation(tmp_path):
    assert load_contract(None).entities == {}
    path = tmp_path / "c.yaml"
    path.write_text("entities:\n  customer:\n    rules:\n      - {field: nope, min: 1}\n")
    with pytest.raises(ConfigError, match="not a customer field"):
        load_contract(path)
    path.write_text("entities:\n  customer:\n    surprise: 1\n")
    with pytest.raises(ConfigError, match="invalid contract"):
        load_contract(path)
    path.write_text("entities:\n  invoice: {}\n")
    with pytest.raises(Exception, match="unknown entity"):
        load_contract(path)


# ---------- reports on sample data ----------
def build_report(name):
    settings = load_settings(name, root=ROOT, environ={})
    contract_ = load_contract(settings.resolve(settings.quality.contract))
    report = QualityReport(name, settings.quality.max_error_rate)
    keys = {}
    for source in settings.sources:
        if source.kind == "rest":
            continue
        mapping = load_mapping(settings.resolve(source.mapping))
        mapped = [m.record for m in mapping.apply_all(read_all(build_connector(source, settings)))]
        result = validate_entity(
            source.entity, mapped, contract_, source=source.name, reference_keys=keys
        )
        keys[source.entity] = {r[get_entity(source.entity).key] for r in result.clean}
        report.results.append(result)
    return report


def test_acme_sample_report():
    report = build_report("acme-retail")
    customers, tickets = report.results
    assert customers.total == 13 and len(customers.rejected) == 5
    assert {i.rule for i in customers.issues} >= {"required", "type", "unique", "contract:min"}
    assert tickets.total == 10 and len(tickets.rejected) == 1
    assert report.passed  # 38% is under the 40% first-load gate
    assert report.worst_error_rate == pytest.approx(5 / 13)


def test_acme_fails_a_tighter_gate():
    report = build_report("acme-retail")
    report.max_error_rate = 0.02
    assert not report.passed
    assert any("above the limit" in r for r in report.reasons())


def test_globex_customers_report():
    report = build_report("globex-telecom")
    (customers,) = report.results
    assert customers.total == 10 and len(customers.rejected) == 2
    assert report.passed


def test_report_outputs(tmp_path):
    report = build_report("acme-retail")
    json_path, md_path = report.write(tmp_path / "out")
    data = json.loads(json_path.read_text())
    assert data["customer"] == "acme-retail" and data["passed"] is True
    assert data["entities"][0]["rejected"] == 5
    md = md_path.read_text()
    assert "**Status: PASSED**" in md and "## Contract checks" in md
    assert "## Problems found" in md


def test_markdown_shows_reasons_and_truncates():
    report = build_report("acme-retail")
    report.max_error_rate = 0.0
    md = report.to_markdown()
    assert "FAILED" in md and "## Why it failed" in md
    from fde_kit import report as report_module

    report_module.MAX_ISSUES_SHOWN = 2
    try:
        assert "more (see the JSON report)" in report.to_markdown()
    finally:
        report_module.MAX_ISSUES_SHOWN = 25
