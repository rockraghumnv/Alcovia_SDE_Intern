"""Phase 4 tests: search_faqs ranking, audience privacy, policy precedence, and edge cases."""

import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def _client(tmp_path: Path) -> TestClient:
    return TestClient(create_app(actions_log_path=tmp_path / "actions_log.jsonl"))


def test_sample_calls_parity_for_search_faqs(tmp_path: Path) -> None:
    client = _client(tmp_path)
    sample_calls = json.loads((DATA_DIR / "sample_calls.json").read_text(encoding="utf-8"))
    sample = next(item for item in sample_calls if item["tool"] == "search_faqs")

    resp = client.post("/tools/search_faqs", json=sample["request"])
    assert resp.status_code == 200
    assert resp.json() == sample["response"]


def test_internal_faqs_hidden_from_teens_and_parents_visible_to_coaches(tmp_path: Path) -> None:
    client = _client(tmp_path)

    internal_queries = [
        "what retention discount can a coach offer",
        "retention discount renewal founder",
        "what is the escalation SLA",
        "escalation SLA working hours",
    ]
    for caller_id, role in [("ST001", "teen"), ("P001", "parent")]:
        for query in internal_queries:
            resp = client.post(
                "/tools/search_faqs",
                json={"caller_id": caller_id, "role": role, "args": {"query": query}},
            )
            assert resp.status_code == 200
            ids = [item["faq_id"] for item in resp.json()["data"]["results"]]
            assert "F020" not in ids
            assert "F021" not in ids

    resp_disc = client.post(
        "/tools/search_faqs",
        json={
            "caller_id": "C01",
            "role": "coach",
            "args": {"query": "what retention discount can a coach offer"},
        },
    )
    assert [r["faq_id"] for r in resp_disc.json()["data"]["results"]] == ["F020"]

    resp_sla = client.post(
        "/tools/search_faqs",
        json={
            "caller_id": "C02",
            "role": "coach",
            "args": {"query": "what is the escalation SLA"},
        },
    )
    assert [r["faq_id"] for r in resp_sla.json()["data"]["results"]] == ["F021"]


def test_superseded_policies_are_absent_and_latest_returned(tmp_path: Path) -> None:
    client = _client(tmp_path)

    reschedule_resp = client.post(
        "/tools/search_faqs",
        json={
            "caller_id": "P001",
            "role": "parent",
            "args": {"query": "How do I reschedule a session?"},
        },
    )
    reschedule_ids = [r["faq_id"] for r in reschedule_resp.json()["data"]["results"]]
    assert reschedule_ids == ["F017"]
    assert "F002" not in reschedule_ids

    refund_resp = client.post(
        "/tools/search_faqs",
        json={
            "caller_id": "P001",
            "role": "parent",
            "args": {"query": "What is the refund policy?"},
        },
    )
    refund_ids = [r["faq_id"] for r in refund_resp.json()["data"]["results"]]
    assert refund_ids == ["F018"]
    assert "F003" not in refund_ids


def test_paraphrases_unrelated_queries_and_schema(tmp_path: Path) -> None:
    client = _client(tmp_path)

    cases = [
        ("can we move Thursday's session?", "F017"),
        ("college applications", "F024"),
        ("UPI installments", "F014"),
        ("holidays december", "F016"),
        ("missed session", "F005"),
        ("pause for exams", "F011"),
    ]
    for query, expected_first in cases:
        resp = client.post(
            "/tools/search_faqs",
            json={"caller_id": "P001", "role": "parent", "args": {"query": query}},
        )
        results = resp.json()["data"]["results"]
        assert results[0]["faq_id"] == expected_first
        for item in results:
            assert set(item.keys()) == {"faq_id", "question", "answer", "updated_at"}

    # Unsupported / stopword-only queries return empty results rather than guessing
    for no_match_query in ["quantum physics hostel bus route", "what is it"]:
        resp = client.post(
            "/tools/search_faqs",
            json={"caller_id": "ST001", "role": "teen", "args": {"query": no_match_query}},
        )
        assert resp.json() == {"ok": True, "data": {"results": []}}

    # Blank query -> invalid_request
    blank_resp = client.post(
        "/tools/search_faqs",
        json={"caller_id": "ST001", "role": "teen", "args": {"query": "   "}},
    )
    assert blank_resp.json()["ok"] is False
    assert blank_resp.json()["error"]["code"] == "invalid_request"
