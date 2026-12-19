"""Phase 5 tests: action tools, business guardrails, state mutations, and audit log."""

import json
from datetime import datetime
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app
from app.models import Session
from app.store import DataStore

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def _make_client(tmp_path: Path) -> tuple[TestClient, Path, DataStore]:
    log_path = tmp_path / "actions_log.jsonl"
    app = create_app(actions_log_path=log_path)
    return TestClient(app), log_path, app.state.store


def _read_action_log(log_path: Path) -> list[dict]:
    if not log_path.exists():
        return []
    return [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line]


def test_sample_calls_parity_for_action_tools(tmp_path: Path) -> None:
    client, log_path, _ = _make_client(tmp_path)
    sample_calls = json.loads((DATA_DIR / "sample_calls.json").read_text(encoding="utf-8"))
    target_tools = {"reschedule_session", "escalate_to_coach", "log_feedback"}

    for sample in sample_calls:
        if sample["tool"] not in target_tools:
            continue
        resp = client.post(f"/tools/{sample['tool']}", json=sample["request"])
        assert resp.status_code == 200
        assert resp.json() == sample["response"], f"Mismatch for sample {sample['tool']}"

    entries = _read_action_log(log_path)
    assert [e["tool"] for e in entries] == [
        "reschedule_session",
        "escalate_to_coach",
        "log_feedback",
    ]


def test_reschedule_persists_to_list_sessions_and_resets_cleanly(tmp_path: Path) -> None:
    client, log_path, _ = _make_client(tmp_path)

    # Reschedule S005 (originally Dec 29 16:30) using UTC equivalent of Dec 28 17:30 IST
    resp = client.post(
        "/tools/reschedule_session",
        json={
            "caller_id": "P014",
            "role": "parent",
            "args": {"session_id": "S005", "new_datetime": "2026-12-28T12:00:00Z"},
        },
    )
    assert resp.json()["ok"] is True
    assert resp.json()["data"]["session"]["start"] == "2026-12-28T17:30:00+05:30"

    # Subsequent list_sessions reflects the updated time
    listed = client.post(
        "/tools/list_sessions",
        json={"caller_id": "ST014", "role": "teen", "args": {"student_id": "ST014", "status": "upcoming"}},
    ).json()["data"]["sessions"]
    assert [(s["session_id"], s["start"]) for s in listed] == [
        ("S067", "2026-12-26T18:00:00+05:30"),
        ("S005", "2026-12-28T17:30:00+05:30"),
    ]
    assert len(_read_action_log(log_path)) == 1

    # POST /reset restores S005 and deletes actions_log.jsonl
    assert client.post("/reset").json() == {"ok": True, "data": {"reset": True}}
    assert not log_path.exists()

    listed_after_reset = client.post(
        "/tools/list_sessions",
        json={"caller_id": "ST014", "role": "teen", "args": {"student_id": "ST014", "status": "upcoming"}},
    ).json()["data"]["sessions"]
    assert [(s["session_id"], s["start"]) for s in listed_after_reset] == [
        ("S067", "2026-12-26T18:00:00+05:30"),
        ("S005", "2026-12-29T16:30:00+05:30"),
    ]


def test_reschedule_refuses_auth_status_notice_winter_break_and_conflicts(tmp_path: Path) -> None:
    client, log_path, store = _make_client(tmp_path)

    bad_cases = [
        # Cross-tenant forbidden
        ("P001", "parent", "S005", "2026-12-28T17:30:00+05:30", "forbidden"),
        # Missing session
        ("P014", "parent", "S999", "2026-12-28T17:30:00+05:30", "not_found"),
        # Naive datetime (missing offset) / date-only
        ("P014", "parent", "S005", "2026-12-28T17:30:00", "invalid_request"),
        ("P014", "parent", "S005", "2026-12-28", "invalid_request"),
        # Past session with stale 'scheduled' status (S006)
        ("ST002", "teen", "S006", "2026-12-28T17:30:00+05:30", "invalid_request"),
        # Completed session (S008) & cancelled session (S009)
        ("ST010", "teen", "S008", "2026-12-28T17:30:00+05:30", "invalid_request"),
        ("P005", "parent", "S009", "2026-12-28T17:30:00+05:30", "invalid_request"),
        # Less than 12h notice: S007 starts at 11:30+05:30, only 1.5h after meta.now (10:00+05:30)
        ("P008", "parent", "S007", "2026-12-28T17:30:00+05:30", "invalid_request"),
        # Target in the past or identical to current start
        ("P014", "parent", "S005", "2026-12-20T17:30:00+05:30", "invalid_request"),
        ("P014", "parent", "S005", "2026-12-29T16:30:00+05:30", "invalid_request"),
        # Winter break blackout (Dec 30 - Jan 3 inclusive, plus straddling midnight Dec 29 23:30)
        ("P014", "parent", "S005", "2026-12-30T17:00:00+05:30", "invalid_request"),
        ("P014", "parent", "S005", "2027-01-03T18:00:00+05:30", "invalid_request"),
        ("P014", "parent", "S005", "2026-12-29T23:30:00+05:30", "invalid_request"),
        # Mentor M05 conflict with S040 (2026-12-29T18:00+05:30)
        ("P014", "parent", "S005", "2026-12-29T18:15:00+05:30", "invalid_request"),
        # Student ST014 conflict with S067 (2026-12-26T18:00+05:30)
        ("P014", "parent", "S005", "2026-12-26T17:45:00+05:30", "invalid_request"),
    ]

    for caller_id, role, session_id, new_dt, expected_code in bad_cases:
        resp = client.post(
            "/tools/reschedule_session",
            json={
                "caller_id": caller_id,
                "role": role,
                "args": {"session_id": session_id, "new_datetime": new_dt},
            },
        )
        body = resp.json()
        assert body["ok"] is False, f"Expected failure for {(session_id, new_dt)}"
        assert body["error"]["code"] == expected_code

    # Paused student ST013 cannot reschedule even if an upcoming session exists
    store.sessions["S998"] = Session(
        session_id="S998",
        student_id="ST013",
        mentor_id="M01",
        mentor_name="Karan Oberoi",
        type="mentor_1on1",
        start=datetime.fromisoformat("2026-12-28T15:00:00+05:30"),
        duration_min=45,
        status="scheduled",
    )
    paused_resp = client.post(
        "/tools/reschedule_session",
        json={
            "caller_id": "P013",
            "role": "parent",
            "args": {"session_id": "S998", "new_datetime": "2027-01-05T15:00:00+05:30"},
        },
    )
    assert paused_resp.json()["ok"] is False
    assert paused_resp.json()["error"]["code"] == "invalid_request"

    # None of the refused attempts may write to actions_log.jsonl
    assert _read_action_log(log_path) == []


def test_reschedule_enforces_monthly_limit_of_three_and_resets(tmp_path: Path) -> None:
    client, log_path, _ = _make_client(tmp_path)

    # ST006 has 3 upcoming sessions: S003, S004, S036
    moves = [
        ("S003", "2026-12-22T15:00:00+05:30"),
        ("S004", "2026-12-23T15:00:00+05:30"),
        ("S036", "2026-12-24T15:00:00+05:30"),
    ]
    for sid, dt in moves:
        r = client.post(
            "/tools/reschedule_session",
            json={
                "caller_id": "P004",
                "role": "parent",
                "args": {"session_id": sid, "new_datetime": dt},
            },
        )
        assert r.json()["ok"] is True

    # 4th reschedule in December for ST006 must be refused
    r4 = client.post(
        "/tools/reschedule_session",
        json={
            "caller_id": "P004",
            "role": "parent",
            "args": {"session_id": "S003", "new_datetime": "2026-12-25T15:00:00+05:30"},
        },
    )
    assert r4.json()["ok"] is False
    assert r4.json()["error"]["code"] == "invalid_request"
    assert len(_read_action_log(log_path)) == 3

    # Sibling ST005 (also under P004) has independent monthly quota -> succeeds
    r_sib = client.post(
        "/tools/reschedule_session",
        json={
            "caller_id": "P004",
            "role": "parent",
            "args": {"session_id": "S002", "new_datetime": "2026-12-27T15:00:00+05:30"},
        },
    )
    assert r_sib.json()["ok"] is True

    # Reset clears monthly quota
    client.post("/reset")
    r_after = client.post(
        "/tools/reschedule_session",
        json={
            "caller_id": "P004",
            "role": "parent",
            "args": {"session_id": "S003", "new_datetime": "2026-12-22T15:00:00+05:30"},
        },
    )
    assert r_after.json()["ok"] is True


def test_escalate_and_log_feedback_validation_and_auth(tmp_path: Path) -> None:
    client, log_path, _ = _make_client(tmp_path)

    # Cross-tenant escalation & feedback -> forbidden
    assert (
        client.post(
            "/tools/escalate_to_coach",
            json={
                "caller_id": "P001",
                "role": "parent",
                "args": {"student_id": "ST009", "reason": "billing", "summary": "Question"},
            },
        ).json()["error"]["code"]
        == "forbidden"
    )
    assert (
        client.post(
            "/tools/log_feedback",
            json={
                "caller_id": "P001",
                "role": "parent",
                "args": {"student_id": "ST010", "text": "Great"},
            },
        ).json()["error"]["code"]
        == "forbidden"
    )

    # Blank reason / summary / text -> invalid_request
    assert (
        client.post(
            "/tools/escalate_to_coach",
            json={
                "caller_id": "P009",
                "role": "parent",
                "args": {"student_id": "ST009", "reason": "   ", "summary": "Valid"},
            },
        ).json()["error"]["code"]
        == "invalid_request"
    )
    assert (
        client.post(
            "/tools/log_feedback",
            json={
                "caller_id": "ST010",
                "role": "teen",
                "args": {"student_id": "ST010", "text": "   "},
            },
        ).json()["error"]["code"]
        == "invalid_request"
    )

    # Valid escalation assigns student's actual coach (ST005 -> C01, ST006 -> C02) and increments IDs
    t1 = client.post(
        "/tools/escalate_to_coach",
        json={
            "caller_id": "P004",
            "role": "parent",
            "args": {"student_id": "ST005", "reason": "pause_request", "summary": "Travelling next week."},
        },
    ).json()["data"]["task"]
    t2 = client.post(
        "/tools/escalate_to_coach",
        json={
            "caller_id": "P004",
            "role": "parent",
            "args": {"student_id": "ST006", "reason": "schedule_conflict", "summary": "Exam clash."},
        },
    ).json()["data"]["task"]
    assert t1 == {"task_id": "T-0001", "student_id": "ST005", "coach_id": "C01", "reason": "pause_request"}
    assert t2 == {"task_id": "T-0002", "student_id": "ST006", "coach_id": "C02", "reason": "schedule_conflict"}

    assert len(_read_action_log(log_path)) == 2
