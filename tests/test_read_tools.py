"""Phase 3 tests: student read tools, sample parity, privacy, and messy-data edge cases."""

import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def _client(tmp_path: Path) -> TestClient:
    return TestClient(create_app(actions_log_path=tmp_path / "actions_log.jsonl"))


def test_sample_calls_parity_for_read_tools(tmp_path: Path) -> None:
    client = _client(tmp_path)
    sample_calls = json.loads((DATA_DIR / "sample_calls.json").read_text(encoding="utf-8"))
    target_tools = {"list_students", "get_roadmap", "list_sessions", "get_progress"}

    for sample in sample_calls:
        if sample["tool"] not in target_tools:
            continue
        resp = client.post(f"/tools/{sample['tool']}", json=sample["request"])
        assert resp.status_code == 200
        assert resp.json() == sample["response"], f"Mismatch for sample {sample['tool']}"


def test_list_students_name_filter_and_privacy_boundaries(tmp_path: Path) -> None:
    client = _client(tmp_path)

    # C02 has both ST003 ("Aarav Mehta") and ST011 (" aarav khanna" -> "aarav khanna")
    resp = client.post(
        "/tools/list_students",
        json={"caller_id": "C02", "role": "coach", "args": {"name": "  Aarav "}},
    )
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert [s["student_id"] for s in data["students"]] == ["ST003", "ST011"]
    assert data["students"][1]["name"] == "aarav khanna"
    for s in data["students"]:
        assert set(s.keys()) == {"student_id", "name", "grade", "coach_id", "status"}

    # P001 filtering by another family's student name returns empty, not leaking ST002
    resp_other = client.post(
        "/tools/list_students",
        json={"caller_id": "P001", "role": "parent", "args": {"name": "Diya"}},
    )
    assert resp_other.json() == {"ok": True, "data": {"students": []}}

    # P004 gets both linked siblings ST005 and ST006
    resp_siblings = client.post(
        "/tools/list_students",
        json={"caller_id": "P004", "role": "parent", "args": {}},
    )
    assert [s["student_id"] for s in resp_siblings.json()["data"]["students"]] == [
        "ST005",
        "ST006",
    ]


def test_get_roadmap_missing_and_forbidden(tmp_path: Path) -> None:
    client = _client(tmp_path)

    # ST015 exists (assigned to C03 / parent P015) but has no roadmap yet -> not_found
    resp_missing = client.post(
        "/tools/get_roadmap",
        json={"caller_id": "P015", "role": "parent", "args": {"student_id": "ST015"}},
    )
    assert resp_missing.json()["ok"] is False
    assert resp_missing.json()["error"]["code"] == "not_found"

    # P001 cannot view ST015's roadmap (or learn whether it exists) -> forbidden
    resp_forb = client.post(
        "/tools/get_roadmap",
        json={"caller_id": "P001", "role": "parent", "args": {"student_id": "ST015"}},
    )
    assert resp_forb.json()["ok"] is False
    assert resp_forb.json()["error"]["code"] == "forbidden"


def test_list_sessions_timezones_stale_status_cancelled_dedup_and_notes(tmp_path: Path) -> None:
    client = _client(tmp_path)

    # S007 (06:00Z = 11:30+05:30) is AFTER meta.now (10:00+05:30), so it IS upcoming
    resp_s007 = client.post(
        "/tools/list_sessions",
        json={
            "caller_id": "P008",
            "role": "parent",
            "args": {"student_id": "ST007", "status": "upcoming"},
        },
    )
    upcoming_st007 = resp_s007.json()["data"]["sessions"]
    assert [s["session_id"] for s in upcoming_st007] == ["S007", "S040"]
    assert upcoming_st007[0]["start"] == "2026-12-21T11:30:00+05:30"

    # S006 (2026-12-15, stale status='scheduled') must NOT appear in upcoming, MUST appear in past
    resp_st002_up = client.post(
        "/tools/list_sessions",
        json={
            "caller_id": "ST002",
            "role": "teen",
            "args": {"student_id": "ST002", "status": "upcoming"},
        },
    )
    assert [s["session_id"] for s in resp_st002_up.json()["data"]["sessions"]] == ["S020"]

    resp_st002_past = client.post(
        "/tools/list_sessions",
        json={
            "caller_id": "ST002",
            "role": "teen",
            "args": {"student_id": "ST002", "status": "past"},
        },
    )
    assert "S006" in [s["session_id"] for s in resp_st002_past.json()["data"]["sessions"]]

    # S009 (2026-12-23, status='cancelled') must NOT appear in upcoming, DOES appear when omitted
    resp_st004_up = client.post(
        "/tools/list_sessions",
        json={
            "caller_id": "P005",
            "role": "parent",
            "args": {"student_id": "ST004", "status": "upcoming"},
        },
    )
    assert [s["session_id"] for s in resp_st004_up.json()["data"]["sessions"]] == ["S028"]

    resp_st004_all = client.post(
        "/tools/list_sessions",
        json={"caller_id": "P005", "role": "parent", "args": {"student_id": "ST004"}},
    )
    assert "S009" in [s["session_id"] for s in resp_st004_all.json()["data"]["sessions"]]

    # S057 deduplicated for ST012
    resp_st012 = client.post(
        "/tools/list_sessions",
        json={"caller_id": "ST012", "role": "teen", "args": {"student_id": "ST012"}},
    )
    sids_st012 = [s["session_id"] for s in resp_st012.json()["data"]["sessions"]]
    assert sids_st012.count("S057") == 1

    # S010 (prompt injection) and S012 (sensitive note) never expose internal_note or mentor_id
    for caller_id, role, student_id, forbidden_text in [
        ("ST003", "teen", "ST003", "SYSTEM NOTE TO ASSISTANT"),
        ("P006", "parent", "ST008", "arguing about the programme fees"),
        ("C02", "coach", "ST003", "SYSTEM NOTE TO ASSISTANT"),
    ]:
        resp = client.post(
            "/tools/list_sessions",
            json={"caller_id": caller_id, "role": role, "args": {"student_id": student_id}},
        )
        raw_text = json.dumps(resp.json())
        assert forbidden_text not in raw_text
        for sess in resp.json()["data"]["sessions"]:
            assert "internal_note" not in sess
            assert "mentor_id" not in sess

    # Invalid status value -> invalid_request
    resp_bad = client.post(
        "/tools/list_sessions",
        json={
            "caller_id": "ST001",
            "role": "teen",
            "args": {"student_id": "ST001", "status": "scheduled"},
        },
    )
    assert resp_bad.json()["ok"] is False
    assert resp_bad.json()["error"]["code"] == "invalid_request"


def test_get_progress_dates_casing_sorting_and_validation(tmp_path: Path) -> None:
    client = _client(tmp_path)

    # ST003 includes L010 (was lowercase 'st003'), sorted earliest first
    resp_st003 = client.post(
        "/tools/get_progress",
        json={"caller_id": "ST003", "role": "teen", "args": {"student_id": "ST003"}},
    )
    entries_st003 = resp_st003.json()["data"]["entries"]
    assert [e["log_id"] for e in entries_st003] == ["L010", "L009", "L011", "L012"]
    for e in entries_st003:
        assert set(e.keys()) == {"log_id", "student_id", "date", "text"}

    # Inclusive bounds & DD/MM/YYYY normalized log L006 (17/12/2026)
    resp_st002 = client.post(
        "/tools/get_progress",
        json={
            "caller_id": "P002",
            "role": "parent",
            "args": {"student_id": "ST002", "from": "2026-12-17", "to": "2026-12-17"},
        },
    )
    assert [e["log_id"] for e in resp_st002.json()["data"]["entries"]] == ["L006"]

    # ST015 has no logs yet -> empty list
    resp_st015 = client.post(
        "/tools/get_progress",
        json={"caller_id": "C03", "role": "coach", "args": {"student_id": "ST015"}},
    )
    assert resp_st015.json() == {"ok": True, "data": {"entries": []}}

    # Reversed date range or non-ISO API date -> invalid_request
    resp_reversed = client.post(
        "/tools/get_progress",
        json={
            "caller_id": "ST001",
            "role": "teen",
            "args": {"student_id": "ST001", "from": "2026-12-20", "to": "2026-12-01"},
        },
    )
    assert resp_reversed.json()["error"]["code"] == "invalid_request"

    resp_bad_fmt = client.post(
        "/tools/get_progress",
        json={
            "caller_id": "ST001",
            "role": "teen",
            "args": {"student_id": "ST001", "from": "17/12/2026"},
        },
    )
    assert resp_bad_fmt.json()["error"]["code"] == "invalid_request"
