"""Phase 1 tests: verify data loading, messy-data normalization, and reset behavior."""

from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from app.main import create_app
from app.store import DataStore


def test_store_loads_meta_now_and_all_entities(tmp_path: Path) -> None:
    store = DataStore(actions_log_path=tmp_path / "actions_log.jsonl")

    assert store.meta.timezone == "Asia/Kolkata"
    assert store.meta.now == datetime.fromisoformat("2026-12-21T10:00:00+05:30")
    assert len(store.students) == 15
    assert len(store.parents) == 15
    assert len(store.coaches) == 3
    assert len(store.roadmaps) == 14
    assert "ST015" not in store.roadmaps
    assert len(store.progress_logs) == 57
    assert len(store.faqs) == 24


def test_store_normalizes_messy_records(tmp_path: Path) -> None:
    store = DataStore(actions_log_path=tmp_path / "actions_log.jsonl")
    ist = ZoneInfo("Asia/Kolkata")

    # ST011 has leading space in raw students.json (" aarav khanna")
    assert store.students["ST011"].name == "aarav khanna"

    # S057 appears twice in raw sessions.json -> deduplicated to 68 unique sessions
    assert len(store.sessions) == 68

    # S007 uses UTC 'Z' (06:00Z == 11:30+05:30 IST, which is AFTER meta.now 10:00+05:30)
    s007 = store.sessions["S007"]
    assert s007.start == datetime(2026, 12, 21, 11, 30, tzinfo=ist)
    assert s007.start > store.meta.now

    # S001 has empty summary_for_family -> normalized to None
    assert store.sessions["S001"].summary_for_family is None

    # L010 has lowercase student_id ("st003") -> normalized to "ST003"
    logs_by_id = {log.log_id: log for log in store.progress_logs}
    assert logs_by_id["L010"].student_id == "ST003"

    # Mixed DD/MM/YYYY dates in progress_logs.json -> parsed cleanly
    assert logs_by_id["L006"].date == date(2026, 12, 17)
    assert logs_by_id["L023"].date == date(2026, 12, 7)
    assert logs_by_id["L042"].date == date(2026, 11, 9)


def test_store_detects_superseded_faqs(tmp_path: Path) -> None:
    store = DataStore(actions_log_path=tmp_path / "actions_log.jsonl")
    faqs_by_id = {faq.faq_id: faq for faq in store.faqs}

    assert faqs_by_id["F002"].superseded_by == "F017"
    assert faqs_by_id["F017"].superseded_by is None
    assert faqs_by_id["F003"].superseded_by == "F018"
    assert faqs_by_id["F018"].superseded_by is None


def test_reset_restores_mutated_state_and_clears_action_log(tmp_path: Path) -> None:
    log_path = tmp_path / "actions_log.jsonl"
    app = create_app(actions_log_path=log_path)
    client = TestClient(app)
    store: DataStore = app.state.store

    # Simulate a mutation and an action log entry
    original_start = store.sessions["S005"].start
    store.sessions["S005"].start = datetime.fromisoformat("2026-12-28T17:30:00+05:30")
    store.append_action_log({"tool": "reschedule_session", "session_id": "S005"})
    assert log_path.exists()

    resp = client.post("/reset")
    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "data": {"reset": True}}

    # Reloaded store reference or app.state.store has original state and no log file
    assert store.sessions["S005"].start == original_start
    assert not log_path.exists()


def test_health_reports_simulated_clock(tmp_path: Path) -> None:
    app = create_app(actions_log_path=tmp_path / "actions_log.jsonl")
    client = TestClient(app)

    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {
        "status": "ok",
        "now": "2026-12-21T10:00:00+05:30",
        "timezone": "Asia/Kolkata",
    }
