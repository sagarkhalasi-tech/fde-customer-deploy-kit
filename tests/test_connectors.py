from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from fde_kit.config import Settings, SourceConfig
from fde_kit.connectors import (
    CsvConnector,
    JsonConnector,
    RestConnector,
    build_connector,
    read_all,
)
from fde_kit.mock_api import create_mock_api, load_tickets
from fde_kit.models import ConfigError, ConnectorError

ROOT = Path(__file__).resolve().parent.parent
ACME = ROOT / "customers" / "acme-retail" / "data"
GLOBEX = ROOT / "customers" / "globex-telecom" / "data"


# ---------- files ----------
def test_csv_reads_sample_file_and_trims_headers():
    rows = read_all(CsvConnector(ACME / "customers.csv", name="crm"))
    assert len(rows) == 13
    assert rows[0]["CustID"] == "C-1001"
    assert "Full Name" in rows[0]


def test_csv_handles_bom_and_header_spaces(tmp_path):
    path = tmp_path / "x.csv"
    path.write_bytes("\ufeff a , b \n1,2\n".encode())
    assert read_all(CsvConnector(path)) == [{"a": "1", "b": "2"}]


def test_csv_missing_and_empty_file(tmp_path):
    with pytest.raises(ConnectorError, match="file not found"):
        read_all(CsvConnector(tmp_path / "nope.csv"))
    empty = tmp_path / "empty.csv"
    empty.write_text("")
    with pytest.raises(ConnectorError, match="empty"):
        read_all(CsvConnector(empty))


def test_json_with_records_key():
    rows = read_all(JsonConnector(ACME / "tickets.json", records_key="tickets"))
    assert len(rows) == 10
    assert rows[0]["TicketNo"] == "T-5001"


def test_json_lines_with_nested_objects():
    rows = read_all(JsonConnector(GLOBEX / "customers.jsonl"))
    assert len(rows) == 10
    assert rows[0]["name"]["first"] == "Noah"


def test_json_plain_list():
    rows = read_all(JsonConnector(GLOBEX / "api_tickets.json"))
    assert len(rows) == 12


def test_json_errors(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{oops")
    with pytest.raises(ConnectorError, match="invalid JSON"):
        read_all(JsonConnector(bad))
    obj = tmp_path / "obj.json"
    obj.write_text('{"a": 1}')
    with pytest.raises(ConnectorError, match="expected a list"):
        read_all(JsonConnector(obj))
    with pytest.raises(ConnectorError, match="not found"):
        read_all(JsonConnector(obj, records_key="missing"))
    lines = tmp_path / "bad.jsonl"
    lines.write_text('{"a": 1}\nnot json\n')
    with pytest.raises(ConnectorError, match="line 2"):
        read_all(JsonConnector(lines))
    arr = tmp_path / "arr.json"
    arr.write_text("[1, 2]")
    with pytest.raises(ConnectorError, match="every record"):
        read_all(JsonConnector(arr))


# ---------- REST ----------
@pytest.fixture()
def tickets():
    return load_tickets(GLOBEX / "api_tickets.json")


def rest(client, **kwargs):
    return RestConnector(
        "http://testserver/api/v1/tickets", client=client, sleep=lambda _s: None, **kwargs
    )


def test_rest_follows_pages(tickets):
    client = TestClient(create_mock_api(tickets))
    rows = read_all(rest(client, page_size=5))
    assert [r["id"] for r in rows] == [t["id"] for t in tickets]
    assert client.get("/api/v1/calls").json()["calls"] == 3  # 12 rows, 5 per page


def test_rest_retries_temporary_errors(tickets):
    client = TestClient(create_mock_api(tickets, fail_first=2))
    assert len(read_all(rest(client))) == 12


def test_rest_gives_up_after_retries(tickets):
    client = TestClient(create_mock_api(tickets, fail_first=10))
    with pytest.raises(ConnectorError, match="giving up"):
        read_all(rest(client, retries=2))


def test_rest_does_not_retry_client_errors(tickets):
    client = TestClient(create_mock_api(tickets, api_key="secret"))
    with pytest.raises(ConnectorError, match="HTTP 401"):
        read_all(rest(client))
    assert client.get("/api/v1/calls").json()["calls"] == 1
    assert len(read_all(rest(client, headers={"X-API-Key": "secret"}))) == 12


def test_rest_bad_payload():
    def handler(request):
        return httpx.Response(200, json={"rows": []})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(ConnectorError, match="no list"):
        read_all(rest(client))


def test_rest_non_json_and_network_error():
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text="hi")))
    with pytest.raises(ConnectorError, match="did not return JSON"):
        read_all(rest(client))

    def boom(request):
        raise httpx.ConnectError("down")

    client = httpx.Client(transport=httpx.MockTransport(boom))
    with pytest.raises(ConnectorError, match="network error"):
        read_all(rest(client, retries=1))


def test_rest_page_limit(tickets):
    client = TestClient(create_mock_api(tickets))
    with pytest.raises(ConnectorError, match="too many pages"):
        read_all(rest(client, page_size=1, max_pages=3))


# ---------- factory ----------
def settings(**kwargs):
    return Settings(base_dir=ACME.parent, **kwargs)


def test_factory_builds_each_kind(tickets):
    s = settings()
    csv_src = SourceConfig(
        name="crm", kind="csv", entity="customer", mapping="m.yaml", path="data/customers.csv"
    )
    json_src = SourceConfig(
        name="desk",
        kind="json",
        entity="ticket",
        mapping="m.yaml",
        path="data/tickets.json",
        records_key="tickets",
    )
    rest_src = SourceConfig(
        name="api", kind="rest", entity="ticket", mapping="m.yaml", url="http://testserver/x"
    )
    assert isinstance(build_connector(csv_src, s), CsvConnector)
    assert len(read_all(build_connector(json_src, s))) == 10
    assert isinstance(build_connector(rest_src, s), RestConnector)


def test_factory_requires_path_or_url():
    with pytest.raises(ConfigError, match="'path'"):
        build_connector(
            SourceConfig(name="a", kind="csv", entity="customer", mapping="m"), settings()
        )
    with pytest.raises(ConfigError, match="'url'"):
        build_connector(
            SourceConfig(name="a", kind="rest", entity="ticket", mapping="m"), settings()
        )


def test_factory_reads_api_key_from_env(monkeypatch):
    monkeypatch.setenv("FDE_GLOBEX_API_API_KEY", "abc")
    src = SourceConfig(name="globex-api", kind="rest", entity="ticket", mapping="m", url="http://x")
    monkeypatch.setenv("FDE_GLOBEX_API_API_KEY", "abc")
    connector = build_connector(src, settings())
    assert connector.headers == {"X-API-Key": "abc"}


def test_factory_url_can_be_overridden_by_env(monkeypatch):
    src = SourceConfig(
        name="support-api", kind="rest", entity="ticket", mapping="m", url="http://a"
    )
    monkeypatch.setenv("FDE_SUPPORT_API_URL", "http://b/api")
    assert build_connector(src, settings()).url == "http://b/api"
    monkeypatch.delenv("FDE_SUPPORT_API_URL")
    assert build_connector(src, settings()).url == "http://a"
