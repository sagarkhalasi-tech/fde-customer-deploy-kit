from pathlib import Path

import pytest

from fde_kit.config import load_settings
from fde_kit.connectors import build_connector, read_all
from fde_kit.mapping import Mapping, get_path, load_mapping, parse_mapping
from fde_kit.mock_api import load_tickets
from fde_kit.models import MappingError

ROOT = Path(__file__).resolve().parent.parent


def one(fields, entity="customer"):
    base = {
        "customer_id": "id",
        "full_name": "name",
        "email": "email",
        "status": "status",
    }
    if entity == "customer":
        fields = {**base, **fields}
    return parse_mapping({"entity": entity, "fields": fields})


def run(mapping: Mapping, raw):
    return mapping.apply(raw)


def test_get_path_nested_and_exact_keys():
    assert get_path({"a": {"b": 1}}, "a.b") == 1
    assert get_path({"a.b": 2, "a": {"b": 1}}, "a.b") == 2
    assert get_path({"a": 1}, "a.b") is None
    assert get_path({}, "x") is None


def test_basic_transforms():
    m = one({"phone": {"source": "p", "transform": ["strip", "digits_plus"]}})
    assert run(m, {"p": " +91 (98) 765-43210 "}).record["phone"] == "+919876543210"
    m = one({"country": {"source": "c", "transform": ["strip", "upper"]}})
    assert run(m, {"c": " in "}).record["country"] == "IN"
    m = one({"full_name": {"source": "n", "transform": ["collapse_spaces", "title"]}})
    assert run(m, {"n": "  priya    NAIR "}).record["full_name"] == "Priya Nair"


def test_number_and_date_transforms():
    m = one(
        {
            "lifetime_value": {"source": "v", "transform": ["to_number"]},
            "signup_date": {"source": "d", "transform": [{"to_date": ["%d/%m/%Y", "iso"]}]},
        }
    )
    result = run(m, {"v": "$1,200.50", "d": "05/03/2024"})
    assert result.record["lifetime_value"] == 1200.5
    assert result.record["signup_date"] == "2024-03-05"
    assert run(m, {"d": "2024-03-05T10:00:00Z"}).record["signup_date"] == "2024-03-05"


def test_map_template_divide_const_default():
    m = one(
        {
            "status": {"source": "s", "transform": [{"map": {"LIVE": "active"}}]},
            "customer_id": {"sources": ["a", "b"], "template": "{0}-{1}"},
            "lifetime_value": {"source": "cents", "transform": [{"divide": 100}, {"round": 1}]},
            "country": {"const": "IN"},
            "phone": {"source": "p", "default": "n/a"},
        }
    )
    result = run(m, {"s": "live", "a": "X", "b": 7, "cents": 12345, "p": ""})
    assert result.record["status"] == "active"
    assert result.record["customer_id"] == "X-7"
    assert result.record["lifetime_value"] == 123.5
    assert result.record["country"] == "IN"
    assert result.record["phone"] == "n/a"


def test_unknown_map_value_is_kept_for_quality_to_flag():
    m = one({"status": {"source": "s", "transform": [{"map": {"live": "active"}}]}})
    assert run(m, {"s": "trial"}).record["status"] == "trial"


def test_template_with_missing_part_gives_none():
    m = one({"full_name": {"sources": ["a", "b"], "template": "{0} {1}"}})
    assert run(m, {"a": "Only"}).record["full_name"] is None


def test_bad_values_become_issues_not_crashes():
    m = one({"lifetime_value": {"source": "v", "transform": ["to_number"]}})
    result = run(m, {"v": "abc"})
    assert result.record["lifetime_value"] is None
    assert "to_number failed" in result.issues[0]


def test_other_converters():
    m = one({"lifetime_value": {"source": "v", "transform": ["to_int"]}})
    assert run(m, {"v": "12"}).record["lifetime_value"] == 12
    assert run(m, {"v": "1.5"}).issues
    m = one({"phone": {"source": "v", "transform": ["to_bool"]}})
    assert run(m, {"v": "Yes"}).record["phone"] is True
    assert run(m, {"v": "maybe"}).issues
    m = one({"phone": {"source": "v", "transform": [{"regex": {"pattern": r"id=(\d+)"}}]}})
    assert run(m, {"v": "id=42"}).record["phone"] == "42"
    assert run(m, {"v": "none"}).issues


def test_output_has_every_canonical_field():
    m = one({})
    assert set(run(m, {}).record) == set(m.entity.field_names())


@pytest.mark.parametrize(
    "data, message",
    [
        ({}, "needs 'entity'"),
        ({"entity": "invoice", "fields": {"a": "b"}}, "unknown entity"),
        ({"entity": "customer", "fields": {}}, "non-empty"),
        ({"entity": "customer", "fields": {"nope": "x"}}, "not a canonical customer field"),
        ({"entity": "customer", "fields": {"email": "e"}}, "required fields not mapped"),
    ],
)
def test_mapping_validation(data, message):
    with pytest.raises(MappingError, match=message):
        parse_mapping(data)


def test_field_rule_validation():
    with pytest.raises(MappingError, match="unknown transform"):
        one({"phone": {"source": "p", "transform": ["shout"]}})
    with pytest.raises(MappingError, match="unknown keys"):
        one({"phone": {"source": "p", "oops": 1}})
    with pytest.raises(MappingError, match="no 'template'"):
        one({"phone": {"sources": ["a", "b"]}})
    with pytest.raises(MappingError, match="needs 'source'"):
        one({"phone": {}})
    with pytest.raises(MappingError, match="string or an object"):
        one({"phone": 5})
    with pytest.raises(MappingError, match="one-key object"):
        one({"phone": {"source": "p", "transform": [{"a": 1, "b": 2}]}})


def test_load_mapping_errors(tmp_path):
    with pytest.raises(MappingError, match="not found"):
        load_mapping(tmp_path / "x.yaml")
    bad = tmp_path / "bad.yaml"
    bad.write_text("a: [")
    with pytest.raises(MappingError, match="bad YAML"):
        load_mapping(bad)


@pytest.mark.parametrize("customer", ["acme-retail", "globex-telecom"])
def test_sample_mappings_load(customer):
    settings = load_settings(customer, root=ROOT, environ={})
    for source in settings.sources:
        mapping = load_mapping(settings.resolve(source.mapping))
        assert mapping.entity.name == source.entity


def test_acme_customers_end_to_end():
    settings = load_settings("acme-retail", root=ROOT, environ={})
    source = settings.sources[0]
    mapping = load_mapping(settings.resolve(source.mapping))
    results = mapping.apply_all(read_all(build_connector(source, settings)))
    first = results[0].record
    assert first["customer_id"] == "C-1001"
    assert first["full_name"] == "Priya Nair"
    assert first["email"] == "priya.nair@example.com"
    assert first["phone"] == "+919876543210"
    assert first["signup_date"] == "2023-03-14"
    assert first["status"] == "active"
    assert first["lifetime_value"] == 1520.5
    assert all(not r.issues for r in results)
    assert results[6].record["lifetime_value"] is None  # empty spend stays empty


def test_acme_tickets_end_to_end():
    settings = load_settings("acme-retail", root=ROOT, environ={})
    source = settings.sources[1]
    mapping = load_mapping(settings.resolve(source.mapping))
    results = mapping.apply_all(read_all(build_connector(source, settings)))
    assert [r.record["priority"] for r in results[:4]] == ["high", "urgent", "medium", "high"]
    assert results[0].record["created_at"] == "2026-01-12"
    assert results[9].record["subject"] is None  # empty title becomes missing


def test_globex_nested_customers_and_api_tickets():
    settings = load_settings("globex-telecom", root=ROOT, environ={})
    cust, tick = settings.sources
    cmap = load_mapping(settings.resolve(cust.mapping))
    first = cmap.apply(read_all(build_connector(cust, settings))[0]).record
    assert first["customer_id"] == "GX-7001"
    assert first["full_name"] == "Noah Fischer"
    assert first["lifetime_value"] == 1540.0
    assert first["status"] == "active"
    tmap = load_mapping(settings.resolve(tick.mapping))
    raw = load_tickets(ROOT / "customers/globex-telecom/data/api_tickets.json")[0]
    record = tmap.apply(raw).record
    assert record["ticket_id"] == "GXT-9001"
    assert record["customer_id"] == "GX-7001"
    assert record["priority"] == "high"
