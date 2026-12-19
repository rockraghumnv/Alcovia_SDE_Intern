"""Phase 6 tests: GET /tools schema discovery and LLM-oriented descriptions."""

from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app


def test_get_tools_returns_all_eight_tools_with_json_schemas_and_error_guide(
    tmp_path: Path,
) -> None:
    client = TestClient(create_app(actions_log_path=tmp_path / "actions_log.jsonl"))

    resp = client.get("/tools")
    assert resp.status_code == 200
    body = resp.json()

    expected_names = [
        "list_students",
        "get_roadmap",
        "list_sessions",
        "get_progress",
        "search_faqs",
        "reschedule_session",
        "escalate_to_coach",
        "log_feedback",
    ]
    tools = {t["name"]: t for t in body["tools"]}
    assert list(tools.keys()) == expected_names

    for name, tool in tools.items():
        assert isinstance(tool["description"], str) and len(tool["description"]) > 40
        schema = tool["parameters"]
        assert schema["type"] == "object"
        assert schema["additionalProperties"] is False
        assert "properties" in schema

    # Specific schema invariants that matter to an LLM caller
    assert tools["list_students"]["parameters"].get("required", []) == []
    assert "from" in tools["get_progress"]["parameters"]["properties"]
    assert "to" in tools["get_progress"]["parameters"]["properties"]
    assert tools["get_progress"]["parameters"]["required"] == ["student_id"]
    assert tools["list_sessions"]["parameters"]["properties"]["status"]["anyOf"][0]["enum"] == [
        "upcoming",
        "past",
    ]
    assert set(tools["reschedule_session"]["parameters"]["required"]) == {
        "session_id",
        "new_datetime",
    }

    assert set(body["error_codes"].keys()) == {
        "forbidden",
        "not_found",
        "invalid_request",
        "needs_clarification",
    }
