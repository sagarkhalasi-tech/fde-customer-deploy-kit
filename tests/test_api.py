from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fde_kit.api import MAX_STORED_RUNS, create_app

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def client():
    return TestClient(create_app(ROOT, environ={}))


def test_index_and_customers(client):
    assert client.get("/").json()["service"] == "fde-customer-deploy-kit"
    assert client.get("/customers").json() == {"customers": ["acme-retail", "globex-telecom"]}


def test_run_and_read_results(client):
    response = client.post("/customers/acme-retail/run")
    assert response.status_code == 200
    body = response.json()
    assert body["passed"] is True and body["totals"]["rejected"] == 6
    run_id = body["run_id"]

    assert client.get(f"/runs/{run_id}").json()["customer"] == "acme-retail"
    report = client.get(f"/runs/{run_id}/report").json()
    assert report["entities"][0]["rejected"] == 5
    markdown = client.get(f"/runs/{run_id}/report.md")
    assert markdown.status_code == 200 and "Data quality report" in markdown.text

    clean = client.get(f"/runs/{run_id}/records/ticket", params={"limit": 2}).json()
    assert clean["count"] == 2 and clean["records"][0]["category"] == "billing"
    rejected = client.get(f"/runs/{run_id}/records/customer", params={"status": "rejected"}).json()
    assert rejected["count"] == 5 and rejected["records"][0]["problems"]


def test_run_with_mock_api_and_no_classification(client):
    response = client.post(
        "/customers/globex-telecom/run", json={"use_mock_api": True, "classify": False}
    )
    body = response.json()
    assert response.status_code == 200 and body["passed"] is True
    assert body["classification"]["provider"] is None


def test_errors(client):
    assert client.post("/customers/nobody/run").status_code == 404
    assert client.get("/runs/nope").status_code == 404
    assert client.get("/runs/nope/report").status_code == 404
    run_id = client.post("/customers/acme-retail/run").json()["run_id"]
    assert (
        client.get(f"/runs/{run_id}/records/ticket", params={"status": "weird"}).status_code == 422
    )


def test_unreachable_rest_source_is_a_failed_run_not_a_crash(client):
    body = client.post("/customers/globex-telecom/run").json()  # no mock API, nothing on :8099
    assert body["passed"] is False
    assert any("support-api" in r for r in body["reasons"])


def test_old_runs_are_dropped():
    app = create_app(ROOT, environ={})
    client = TestClient(app)
    first = client.post("/customers/acme-retail/run").json()["run_id"]
    for _ in range(MAX_STORED_RUNS):
        client.post("/customers/acme-retail/run")
    assert client.get(f"/runs/{first}").status_code == 404


def test_suggest_mapping_endpoint(client):
    rows = [{"CustID": "1", "E-mail": "a@b.co", "Phone": "123"}]
    body = client.post("/assist/suggest-mapping", json={"entity": "customer", "rows": rows}).json()
    assert {s["target"] for s in body["suggestions"]} == {"customer_id", "email", "phone"}
    assert "DRAFT" in body["draft_yaml"]


def test_suggest_mapping_validation(client):
    assert client.post("/assist/suggest-mapping", json={"rows": []}).status_code == 422
    bad = client.post("/assist/suggest-mapping", json={"entity": "invoice", "rows": [{"a": 1}]})
    assert bad.status_code == 422


def test_classify_endpoint(client):
    body = client.post(
        "/assist/classify-ticket", json={"subject": "Refund please", "body": "I was charged twice"}
    ).json()
    assert body["category"] == "billing" and body["origin"] == "llm"


def test_real_llm_without_key_gives_503():
    client = TestClient(create_app(ROOT, environ={"FDE_LLM__PROVIDER": "openai"}))
    response = client.post("/assist/classify-ticket", json={"subject": "x"})
    assert response.status_code == 503
    assert "FDE_LLM_API_KEY" in response.json()["detail"]
