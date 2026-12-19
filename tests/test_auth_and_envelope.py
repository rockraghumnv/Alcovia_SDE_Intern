"""Phase 2 tests: centralized caller auth, RBAC privacy boundaries, and HTTP envelope."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict

from app.auth import authenticate_caller, authorize_session, authorize_student
from app.errors import ToolCallError
from app.main import create_app
from app.store import DataStore
from app.tools import ToolRegistry, ToolSpec


def test_authenticate_caller_valid_roles_and_scopes(tmp_path: Path) -> None:
    store = DataStore(actions_log_path=tmp_path / "actions_log.jsonl")

    teen = authenticate_caller(store, "st001", "teen")
    assert teen.caller_id == "ST001"
    assert teen.role == "teen"
    assert teen.allowed_student_ids == frozenset({"ST001"})

    # P004 is parent of both ST005 and ST006
    parent = authenticate_caller(store, "P004", "PARENT")
    assert parent.caller_id == "P004"
    assert parent.role == "parent"
    assert parent.allowed_student_ids == frozenset({"ST005", "ST006"})

    # C01 manages ST001, ST002, ST005, ST008, ST012
    coach = authenticate_caller(store, "c01", "coach")
    assert coach.caller_id == "C01"
    assert coach.allowed_student_ids == frozenset({"ST001", "ST002", "ST005", "ST008", "ST012"})


def test_authenticate_caller_rejects_spoofing_unknown_and_invalid_roles(tmp_path: Path) -> None:
    store = DataStore(actions_log_path=tmp_path / "actions_log.jsonl")

    # Unknown caller IDs -> forbidden
    with pytest.raises(ToolCallError) as exc_info:
        authenticate_caller(store, "P999", "parent")
    assert exc_info.value.code == "forbidden"

    # Cross-role spoofing (P001 is a parent, not a teen or coach) -> forbidden
    for spoofed_role in ("teen", "coach"):
        with pytest.raises(ToolCallError) as exc_info:
            authenticate_caller(store, "P001", spoofed_role)
        assert exc_info.value.code == "forbidden"

    # Invalid role -> invalid_request
    with pytest.raises(ToolCallError) as exc_info:
        authenticate_caller(store, "P001", "admin")
    assert exc_info.value.code == "invalid_request"

    # Blank caller_id -> invalid_request
    with pytest.raises(ToolCallError) as exc_info:
        authenticate_caller(store, "   ", "parent")
    assert exc_info.value.code == "invalid_request"


def test_authorize_student_enforces_rbac_and_prevents_enumeration(tmp_path: Path) -> None:
    store = DataStore(actions_log_path=tmp_path / "actions_log.jsonl")

    # Dual parents P006 and P007 both have access to ST008
    p006 = authenticate_caller(store, "P006", "parent")
    p007 = authenticate_caller(store, "P007", "parent")
    assert authorize_student(store, p006, "ST008").student_id == "ST008"
    assert authorize_student(store, p007, "ST008").student_id == "ST008"

    # ST001 cannot access another student OR probe whether ST999 exists
    teen1 = authenticate_caller(store, "ST001", "teen")
    for target in ("ST002", "ST999"):
        with pytest.raises(ToolCallError) as exc_info:
            authorize_student(store, teen1, target)
        assert exc_info.value.code == "forbidden"

    # Siblings ST005 (C01) and ST006 (C02) have different coaches
    c01 = authenticate_caller(store, "C01", "coach")
    assert authorize_student(store, c01, "ST005").student_id == "ST005"
    with pytest.raises(ToolCallError) as exc_info:
        authorize_student(store, c01, "ST006")
    assert exc_info.value.code == "forbidden"


def test_authorize_session_enforces_student_ownership(tmp_path: Path) -> None:
    store = DataStore(actions_log_path=tmp_path / "actions_log.jsonl")

    # S005 belongs to ST014 -> parent P014 allowed, P001 forbidden
    p014 = authenticate_caller(store, "P014", "parent")
    p001 = authenticate_caller(store, "P001", "parent")
    session, student = authorize_session(store, p014, "s005")
    assert session.session_id == "S005"
    assert student.student_id == "ST014"

    with pytest.raises(ToolCallError) as exc_info:
        authorize_session(store, p001, "S005")
    assert exc_info.value.code == "forbidden"

    with pytest.raises(ToolCallError) as exc_info:
        authorize_session(store, p001, "S999")
    assert exc_info.value.code == "not_found"


def test_http_envelope_handles_dispatch_validation_and_errors(tmp_path: Path) -> None:
    class ProbeArgs(BaseModel):
        model_config = ConfigDict(extra="forbid")
        student_id: str

    def probe_handler(store: DataStore, caller, args: ProbeArgs):
        student = authorize_student(store, caller, args.student_id)
        return {"student_id": student.student_id}

    registry = ToolRegistry()
    registry.register(
        ToolSpec(
            name="_probe",
            description="Test probe",
            args_model=ProbeArgs,
            handler=probe_handler,
        )
    )
    app = create_app(actions_log_path=tmp_path / "actions_log.jsonl", registry=registry)
    client = TestClient(app)

    # 1. Valid call -> ok: true, data only (no error key)
    ok_resp = client.post(
        "/tools/_probe",
        json={"caller_id": "P001", "role": "parent", "args": {"student_id": "ST001"}},
    )
    assert ok_resp.status_code == 200
    assert ok_resp.json() == {"ok": True, "data": {"student_id": "ST001"}}

    # 2. Cross-tenant access -> ok: false, forbidden (no data key)
    forb_resp = client.post(
        "/tools/_probe",
        json={"caller_id": "P001", "role": "parent", "args": {"student_id": "ST002"}},
    )
    assert forb_resp.status_code == 200
    assert forb_resp.json()["ok"] is False
    assert forb_resp.json()["error"]["code"] == "forbidden"
    assert "data" not in forb_resp.json()

    # 3. Unknown tool -> ok: false, not_found
    unk_resp = client.post(
        "/tools/nonexistent_tool",
        json={"caller_id": "P001", "role": "parent", "args": {}},
    )
    assert unk_resp.status_code == 200
    assert unk_resp.json()["ok"] is False
    assert unk_resp.json()["error"]["code"] == "not_found"

    # 4. Unknown extra argument rejected -> invalid_request
    extra_resp = client.post(
        "/tools/_probe",
        json={
            "caller_id": "P001",
            "role": "parent",
            "args": {"student_id": "ST001", "extra": 123},
        },
    )
    assert extra_resp.status_code == 200
    assert extra_resp.json()["ok"] is False
    assert extra_resp.json()["error"]["code"] == "invalid_request"

    # 5. Malformed request envelope (missing caller_id / broken JSON) -> invalid_request envelope
    missing_resp = client.post("/tools/_probe", json={"role": "parent"})
    assert missing_resp.status_code == 400
    assert missing_resp.json()["ok"] is False
    assert missing_resp.json()["error"]["code"] == "invalid_request"

    broken_json_resp = client.post(
        "/tools/_probe",
        content="{not valid json",
        headers={"Content-Type": "application/json"},
    )
    assert broken_json_resp.status_code == 400
    assert broken_json_resp.json()["ok"] is False
    assert broken_json_resp.json()["error"]["code"] == "invalid_request"
