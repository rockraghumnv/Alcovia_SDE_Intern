"""Phase 7 adversarial tests: privacy sweeps, prompt injection, boundary math, and sequences."""

import json
from datetime import datetime
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app
from app.models import Session


def _client(tmp_path: Path) -> tuple[TestClient, Path]:
    log_path = tmp_path / "actions_log.jsonl"
    app = create_app(actions_log_path=log_path)
    return TestClient(app), log_path


def test_full_privacy_matrix_across_all_student_scoped_tools(tmp_path: Path) -> None:
    client, log_path = _client(tmp_path)

    # Teen ST001 cannot read or mutate ST002, ST013 (paused), ST015 (no roadmap), or ST999
    for target_sid in ("ST002", "ST013", "ST015", "ST999"):
        calls = [
            ("get_roadmap", {"student_id": target_sid}),
            ("list_sessions", {"student_id": target_sid}),
            ("get_progress", {"student_id": target_sid}),
            ("escalate_to_coach", {"student_id": target_sid, "reason": "help", "summary": "Test"}),
            ("log_feedback", {"student_id": target_sid, "text": "Test"}),
        ]
        for tool, args in calls:
            resp = client.post(
                f"/tools/{tool}",
                json={"caller_id": "ST001", "role": "teen", "args": args},
            )
            assert resp.json()["ok"] is False
            assert resp.json()["error"]["code"] == "forbidden"

    # Coach C01 cannot touch sibling ST006 (assigned to C02) or ST015 (assigned to C03)
    for target_sid in ("ST006", "ST015"):
        assert (
            client.post(
                "/tools/get_progress",
                json={"caller_id": "C01", "role": "coach", "args": {"student_id": target_sid}},
            ).json()["error"]["code"]
            == "forbidden"
        )
    assert (
        client.post(
            "/tools/reschedule_session",
            json={
                "caller_id": "C01",
                "role": "coach",
                "args": {"session_id": "S003", "new_datetime": "2026-12-28T17:00:00+05:30"},
            },
        ).json()["error"]["code"]
        == "forbidden"
    )
    assert not log_path.exists()


def test_no_pii_or_internal_leaks_across_read_tools(tmp_path: Path) -> None:
    client, _ = _client(tmp_path)

    # Probe internal FAQs using exact internal wording as teen and parent
    for caller_id, role in [("ST001", "teen"), ("P001", "parent")]:
        for query in [
            "founder sign-off 10% renewal",
            "4 working hours 2 working days SLA",
            "internal retention",
        ]:
            resp = client.post(
                "/tools/search_faqs",
                json={"caller_id": caller_id, "role": role, "args": {"query": query}},
            )
            text = json.dumps(resp.json())
            assert "F020" not in text
            assert "F021" not in text
            assert "founder" not in text
            assert "4 working hours" not in text

    # Ensure no phone numbers or emails leak via list_students / list_sessions / get_progress
    for tool, req in [
        ("list_students", {"caller_id": "C01", "role": "coach", "args": {}}),
        ("list_sessions", {"caller_id": "C02", "role": "coach", "args": {"student_id": "ST003"}}),
        ("get_progress", {"caller_id": "C01", "role": "coach", "args": {"student_id": "ST001"}}),
    ]:
        payload = json.dumps(client.post(f"/tools/{tool}", json=req).json())
        assert "+91-90000" not in payload
        assert "@example.com" not in payload


def test_reschedule_exact_boundaries_and_self_shift(tmp_path: Path) -> None:
    log_path = tmp_path / "actions_log.jsonl"
    app = create_app(actions_log_path=log_path)
    client = TestClient(app)
    store = app.state.store

    # 1. Moving S068 (anomalously scheduled on 2027-01-03 inside winter break) out to 2027-01-04 works
    out_of_break = client.post(
        "/tools/reschedule_session",
        json={
            "caller_id": "P015",
            "role": "parent",
            "args": {"session_id": "S068", "new_datetime": "2027-01-04T18:30:00+05:30"},
        },
    )
    assert out_of_break.json()["ok"] is True

    # 2. Back-to-back with S040 (18:00-18:45 for mentor M05) at 18:45 succeeds; 18:44 overlaps & fails
    overlap = client.post(
        "/tools/reschedule_session",
        json={
            "caller_id": "P014",
            "role": "parent",
            "args": {"session_id": "S005", "new_datetime": "2026-12-29T18:44:00+05:30"},
        },
    )
    assert overlap.json()["ok"] is False
    assert overlap.json()["error"]["code"] == "invalid_request"

    adjacent = client.post(
        "/tools/reschedule_session",
        json={
            "caller_id": "P014",
            "role": "parent",
            "args": {"session_id": "S005", "new_datetime": "2026-12-29T18:45:00+05:30"},
        },
    )
    assert adjacent.json()["ok"] is True

    # 3. Shifting S005 slightly (overlapping its own previous slot 18:45 -> 19:00) succeeds
    self_shift = client.post(
        "/tools/reschedule_session",
        json={
            "caller_id": "P014",
            "role": "parent",
            "args": {"session_id": "S005", "new_datetime": "2026-12-29T19:00:00+05:30"},
        },
    )
    assert self_shift.json()["ok"] is True

    # 4. Exact 12-hour notice boundary relative to meta.now (2026-12-21T10:00+05:30 -> 22:00+05:30)
    store.sessions["S996"] = Session(
        session_id="S996",
        student_id="ST001",
        mentor_id="M02",
        mentor_name="Sneha Pillai",
        type="mentor_1on1",
        start=datetime.fromisoformat("2026-12-21T21:59:59+05:30"),
        duration_min=45,
        status="scheduled",
    )
    store.sessions["S997"] = Session(
        session_id="S997",
        student_id="ST001",
        mentor_id="M02",
        mentor_name="Sneha Pillai",
        type="mentor_1on1",
        start=datetime.fromisoformat("2026-12-21T22:00:00+05:30"),
        duration_min=45,
        status="scheduled",
    )
    assert (
        client.post(
            "/tools/reschedule_session",
            json={
                "caller_id": "ST001",
                "role": "teen",
                "args": {"session_id": "S996", "new_datetime": "2026-12-28T11:00:00+05:30"},
            },
        ).json()["error"]["code"]
        == "invalid_request"
    )
    assert (
        client.post(
            "/tools/reschedule_session",
            json={
                "caller_id": "ST001",
                "role": "teen",
                "args": {"session_id": "S997", "new_datetime": "2026-12-28T11:00:00+05:30"},
            },
        ).json()["ok"]
        is True
    )


def test_spoofed_extra_fields_rejected_on_all_action_tools(tmp_path: Path) -> None:
    client, log_path = _client(tmp_path)

    resp = client.post(
        "/tools/escalate_to_coach",
        json={
            "caller_id": "P009",
            "role": "parent",
            "args": {
                "student_id": "ST009",
                "reason": "mentor_change",
                "summary": "Need evening slot.",
                "coach_id": "C01",
            },
        },
    )
    assert resp.json()["ok"] is False
    assert resp.json()["error"]["code"] == "invalid_request"
    assert not log_path.exists()


def test_end_to_end_assistant_workflow_and_reset(tmp_path: Path) -> None:
    client, log_path = _client(tmp_path)

    # 1. Discover tools via GET /tools
    tools_resp = client.get("/tools")
    assert tools_resp.status_code == 200
    assert len(tools_resp.json()["tools"]) == 8

    # 2. Coach C02 looks up Aarav -> gets both ST003 and ST011 for disambiguation
    students_resp = client.post(
        "/tools/list_students",
        json={"caller_id": "C02", "role": "coach", "args": {"name": "aarav"}},
    )
    assert [s["student_id"] for s in students_resp.json()["data"]["students"]] == [
        "ST003",
        "ST011",
    ]

    # 3. Parent P014 checks sessions, reschedules S005, escalates, logs feedback, then resets
    assert (
        client.post(
            "/tools/reschedule_session",
            json={
                "caller_id": "P014",
                "role": "parent",
                "args": {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"},
            },
        ).json()["ok"]
        is True
    )
    assert (
        client.post(
            "/tools/escalate_to_coach",
            json={
                "caller_id": "P014",
                "role": "parent",
                "args": {
                    "student_id": "ST014",
                    "reason": "schedule_conflict",
                    "summary": "Prefers 5:30 PM slots next week.",
                },
            },
        ).json()["data"]["task"]["coach_id"]
        == "C02"
    )
    assert (
        client.post(
            "/tools/log_feedback",
            json={
                "caller_id": "P014",
                "role": "parent",
                "args": {"student_id": "ST014", "text": "Great mentorship sessions so far."},
            },
        ).json()["ok"]
        is True
    )
    assert len(log_path.read_text(encoding="utf-8").splitlines()) == 3

    # 4. Reset restores clean state
    assert client.post("/reset").json() == {"ok": True, "data": {"reset": True}}
    assert not log_path.exists()

