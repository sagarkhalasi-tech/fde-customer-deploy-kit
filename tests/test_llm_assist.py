import json
from pathlib import Path

import httpx
import pytest
import yaml

from fde_kit.assist import (
    apply_categories,
    classify_tickets,
    flatten_columns,
    suggest_mappings,
    suggestions_to_yaml,
)
from fde_kit.config import LLMSettings
from fde_kit.connectors import CsvConnector, JsonConnector, read_all
from fde_kit.llm import (
    LLMError,
    MockLLM,
    OpenAICompatLLM,
    build_provider,
    extract_json,
)
from fde_kit.mapping import parse_mapping
from fde_kit.models import ConfigError

ROOT = Path(__file__).resolve().parent.parent
ACME = ROOT / "customers/acme-retail/data"
GLOBEX = ROOT / "customers/globex-telecom/data"


class Scripted:
    """A fake LLM that returns prepared answers one by one."""

    name = "scripted"

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = 0

    def complete(self, system, prompt):
        self.calls += 1
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


# ---------- json helper ----------
def test_extract_json_handles_fences_and_noise():
    assert extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert extract_json('Sure! {"a": {"b": 2}} Hope it helps.') == {"a": {"b": 2}}
    with pytest.raises(LLMError, match="no JSON"):
        extract_json("nothing here")
    with pytest.raises(LLMError, match="not valid JSON"):
        extract_json("{oops")


# ---------- providers ----------
def test_build_provider_mock_and_openai(monkeypatch):
    assert isinstance(build_provider(LLMSettings()), MockLLM)
    with pytest.raises(ConfigError, match="FDE_LLM_API_KEY"):
        build_provider(LLMSettings(provider="openai"), environ={})
    real = build_provider(
        LLMSettings(provider="openai", model="m1"), environ={"FDE_LLM_API_KEY": "k"}
    )
    assert isinstance(real, OpenAICompatLLM) and "m1" in real.name


def test_openai_compat_request_and_response():
    seen = {}

    def handler(request: httpx.Request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": "hello"}}]})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    llm = OpenAICompatLLM("https://llm.example/v1/", "m1", "secret", client=client)
    assert llm.complete("sys", "hi") == "hello"
    assert seen["url"] == "https://llm.example/v1/chat/completions"
    assert seen["auth"] == "Bearer secret"
    assert seen["body"]["temperature"] == 0
    assert seen["body"]["messages"][1] == {"role": "user", "content": "hi"}


def test_openai_compat_errors():
    def make(handler):
        return OpenAICompatLLM(
            "http://x", "m", "k", client=httpx.Client(transport=httpx.MockTransport(handler))
        )

    with pytest.raises(LLMError, match="HTTP 500"):
        make(lambda r: httpx.Response(500)).complete("s", "p")
    with pytest.raises(LLMError, match="unexpected shape"):
        make(lambda r: httpx.Response(200, json={"nope": 1})).complete("s", "p")

    def boom(request):
        raise httpx.ConnectError("down")

    with pytest.raises(LLMError, match="could not reach"):
        make(boom).complete("s", "p")


def test_mock_rejects_unknown_prompts():
    with pytest.raises(LLMError, match="TASK and INPUT"):
        MockLLM().complete("s", "hello")
    with pytest.raises(LLMError, match="does not know"):
        MockLLM().complete("s", 'TASK: dance\nINPUT: {"a": 1}')


# ---------- mapping suggestions ----------
def test_flatten_columns():
    cols = flatten_columns([{"a": {"b": "1"}, "c": ""}, {"a": {"b": "2"}, "c": "x"}], max_samples=1)
    assert cols == {"a.b": ["1"], "c": ["x"]}


def test_suggests_acme_customer_columns():
    rows = read_all(CsvConnector(ACME / "customers.csv"))
    found = {s.target: s.source for s in suggest_mappings(MockLLM(), "customer", rows)}
    assert found == {
        "customer_id": "CustID",
        "full_name": "Full Name",
        "email": "E-mail",
        "phone": "Phone",
        "country": "Country",
        "signup_date": "Joined",
        "status": "Account State",
        "lifetime_value": "Total Spend",
    }


def test_suggests_nested_globex_columns_and_flags_gaps():
    rows = read_all(JsonConnector(GLOBEX / "customers.jsonl"))
    suggestions = suggest_mappings(MockLLM(), "customer", rows)
    found = {s.target: s.source for s in suggestions}
    assert found["email"] == "contact.email" and found["phone"] == "contact.mobile"
    assert "full_name" not in found
    draft = suggestions_to_yaml("customer", suggestions)
    assert "DRAFT" in draft and "TODO: required fields without a match: full_name" in draft


def test_suggests_ticket_columns():
    rows = read_all(JsonConnector(ACME / "tickets.json", records_key="tickets"))
    found = {s.target: s.source for s in suggest_mappings(MockLLM(), "ticket", rows)}
    assert found["ticket_id"] == "TicketNo" and found["customer_id"] == "CustomerRef"
    assert found["priority"] == "Severity"


def test_draft_yaml_is_a_valid_mapping_when_complete():
    rows = read_all(CsvConnector(ACME / "customers.csv"))
    draft = suggestions_to_yaml("customer", suggest_mappings(MockLLM(), "customer", rows))
    mapping = parse_mapping(yaml.safe_load(draft))
    result = mapping.apply(rows[0])
    assert result.record["email"] == "priya.nair@example.com"
    # The draft guesses ISO dates, but Acme uses DD/MM/YYYY. This is why a human reviews drafts.
    assert result.issues == [
        "signup_date: to_date failed ('14/03/2023' does not match date format ['iso'])"
    ]


def test_min_confidence_filters_draft():
    rows = read_all(CsvConnector(ACME / "customers.csv"))
    suggestions = suggest_mappings(MockLLM(), "customer", rows)
    draft = suggestions_to_yaml("customer", suggestions, min_confidence=0.9)
    assert "lifetime_value" not in draft  # confidence 0.82 is below the bar


def test_invented_fields_and_columns_are_dropped():
    answer = json.dumps(
        {
            "suggestions": [
                {"target": "email", "source": "mail", "confidence": 2},
                {"target": "favourite_colour", "source": "mail", "confidence": 0.9},
                {"target": "phone", "source": "ghost_column", "confidence": 0.9},
                {"target": "email", "source": "other", "confidence": 0.5},
                {"target": "phone", "source": "mail", "confidence": "high"},
                "junk",
            ]
        }
    )
    got = suggest_mappings(Scripted(answer), "customer", [{"mail": "a@b.co", "other": "x"}])
    assert [(s.target, s.source, s.confidence) for s in got] == [("email", "mail", 1.0)]


def test_bad_suggestion_answers_raise():
    with pytest.raises(LLMError, match="no 'suggestions'"):
        suggest_mappings(Scripted('{"x": 1}'), "customer", [{"a": "1"}])


# ---------- ticket classification ----------
def _tickets(rows, id_key, subject_key, body_key):
    return [{"ticket_id": r[id_key], "subject": r[subject_key], "body": r[body_key]} for r in rows]


def test_mock_classifies_acme_tickets():
    rows = read_all(JsonConnector(ACME / "tickets.json", records_key="tickets"))
    results = classify_tickets(MockLLM(), _tickets(rows, "TicketNo", "Title", "Message"))
    assert [r.category for r in results] == [
        "billing", "technical", "account", "shipping", "billing",
        "account", "technical", "other", "shipping", "other",
    ]  # fmt: skip
    assert all(r.origin == "llm" for r in results)


def test_mock_classifies_globex_tickets():
    rows = read_all(JsonConnector(GLOBEX / "api_tickets.json"))
    results = classify_tickets(MockLLM(), _tickets(rows, "id", "summary", "details"))
    assert [r.category for r in results][:4] == ["billing", "technical", "account", "shipping"]
    assert len(results) == 12


def test_bad_answers_fall_back_to_other_after_retry():
    llm = Scripted("not json", '{"category": "weather", "confidence": 1}')
    (result,) = classify_tickets(llm, [{"ticket_id": "T1", "subject": "s", "body": "b"}])
    assert (result.category, result.origin) == ("other", "fallback")
    assert llm.calls == 2  # one try + one retry


def test_retry_can_recover():
    llm = Scripted(LLMError("boom"), '{"category": "billing", "confidence": 0.8}')
    (result,) = classify_tickets(llm, [{"ticket_id": "T1", "subject": "s", "body": "b"}])
    assert (result.category, result.origin) == ("billing", "llm")


def test_low_confidence_falls_back():
    llm = Scripted('{"category": "billing", "confidence": 0.2}')
    (result,) = classify_tickets(
        llm, [{"ticket_id": "T1", "subject": "s", "body": "b"}], min_confidence=0.5
    )
    assert (result.category, result.origin) == ("other", "fallback")


def test_existing_category_is_kept_and_duplicates_are_cached():
    llm = Scripted('{"category": "technical", "confidence": 0.9}')
    tickets = [
        {"ticket_id": "T1", "subject": "same", "body": "same"},
        {"ticket_id": "T2", "subject": "same", "body": "same"},
        {"ticket_id": "T3", "subject": "x", "body": "y", "category": "billing"},
    ]
    results = classify_tickets(llm, tickets)
    assert llm.calls == 1
    assert [(r.category, r.origin) for r in results] == [
        ("technical", "llm"),
        ("technical", "llm"),
        ("billing", "existing"),
    ]
    updated = apply_categories(tickets, results)
    assert [t["category"] for t in updated] == ["technical", "technical", "billing"]
    assert "category" not in tickets[0]  # input is not changed
