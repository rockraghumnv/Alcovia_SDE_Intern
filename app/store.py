"""In-memory data loading, messy-data normalization, state management, and reset."""

from __future__ import annotations

import json
import threading
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from app.models import (
    FAQ,
    Coach,
    CoachTask,
    FeedbackRecord,
    Goal,
    MetaInfo,
    Milestone,
    Parent,
    ProgressLog,
    Roadmap,
    Session,
    Student,
)

DEFAULT_DATA_DIR = Path(__file__).resolve().parent.parent / "data"
DEFAULT_ACTIONS_LOG_PATH = Path(__file__).resolve().parent.parent / "actions_log.jsonl"


def normalize_whitespace(value: str) -> str:
    """Collapse surrounding and repeated whitespace."""
    return " ".join(value.split())


def normalize_id(value: str) -> str:
    """Normalize entity identifiers (e.g., 'st003' -> 'ST003')."""
    return value.strip().upper()


def empty_to_none(value: str | None) -> str | None:
    """Convert blank strings to None while preserving non-empty text."""
    if value is None:
        return None
    stripped = value.strip()
    return stripped if stripped else None


def parse_iso_datetime(value: str, target_tz: ZoneInfo) -> datetime:
    """Parse an ISO-8601 timestamp with timezone offset and convert to target_tz."""
    dt = datetime.fromisoformat(value.strip())
    if dt.tzinfo is None:
        raise ValueError(f"Timestamp missing timezone offset: {value!r}")
    return dt.astimezone(target_tz)


def parse_flexible_date(value: str) -> date:
    """Parse either YYYY-MM-DD or DD/MM/YYYY date strings found in operations data."""
    cleaned = value.strip()
    try:
        return date.fromisoformat(cleaned)
    except ValueError:
        pass
    try:
        return datetime.strptime(cleaned, "%d/%m/%Y").date()
    except ValueError as exc:
        raise ValueError(f"Unsupported date format: {value!r}") from exc


class DataStore:
    """Holds normalized program data and mutable action state with clean reset support."""

    def __init__(
        self,
        data_dir: Path | str = DEFAULT_DATA_DIR,
        actions_log_path: Path | str = DEFAULT_ACTIONS_LOG_PATH,
    ) -> None:
        self.lock = threading.RLock()
        self.data_dir = Path(data_dir)
        self.actions_log_path = Path(actions_log_path)

        self.meta: MetaInfo
        self.tz: ZoneInfo
        self.students: dict[str, Student] = {}
        self.parents: dict[str, Parent] = {}
        self.coaches: dict[str, Coach] = {}
        self.roadmaps: dict[str, Roadmap] = {}
        self.sessions: dict[str, Session] = {}
        self.progress_logs: list[ProgressLog] = []
        self.faqs: list[FAQ] = []

        # Mutable action state cleared on reset
        self.rescheduled_history: dict[str, list[datetime]] = {}
        self.tasks: list[CoachTask] = []
        self.feedbacks: list[FeedbackRecord] = []
        self._task_seq = 0
        self._feedback_seq = 0

        self.load()

    def _read_json(self, filename: str) -> Any:
        return json.loads((self.data_dir / filename).read_text(encoding="utf-8"))

    def load(self) -> None:
        """Load and normalize all datasets from data_dir without touching disk files."""
        raw_meta = self._read_json("meta.json")
        self.tz = ZoneInfo(raw_meta["timezone"])
        self.meta = MetaInfo(
            now=parse_iso_datetime(raw_meta["now"], self.tz),
            timezone=raw_meta["timezone"],
        )

        self.students = {
            normalize_id(item["student_id"]): Student(
                student_id=normalize_id(item["student_id"]),
                name=normalize_whitespace(item["name"]),
                grade=item["grade"],
                coach_id=normalize_id(item["coach_id"]),
                parent_ids=[normalize_id(pid) for pid in item["parent_ids"]],
                status=item["status"].strip().lower(),
                joined_on=parse_flexible_date(item["joined_on"]),
                phone=item["phone"].strip(),
            )
            for item in self._read_json("students.json")
        }

        self.parents = {
            normalize_id(item["parent_id"]): Parent(
                parent_id=normalize_id(item["parent_id"]),
                name=normalize_whitespace(item["name"]),
                student_ids=[normalize_id(sid) for sid in item["student_ids"]],
                phone=item["phone"].strip(),
                email=item["email"].strip(),
            )
            for item in self._read_json("parents.json")
        }

        self.coaches = {
            normalize_id(item["coach_id"]): Coach(
                coach_id=normalize_id(item["coach_id"]),
                name=normalize_whitespace(item["name"]),
                email=item["email"].strip(),
                student_ids=[normalize_id(sid) for sid in item["student_ids"]],
            )
            for item in self._read_json("coaches.json")
        }

        self.roadmaps = {}
        for item in self._read_json("roadmaps.json"):
            sid = normalize_id(item["student_id"])
            goals = [
                Goal(
                    goal_id=g["goal_id"].strip(),
                    title=g["title"].strip(),
                    milestones=[
                        Milestone(
                            milestone_id=m["milestone_id"].strip(),
                            title=m["title"].strip(),
                            status=m["status"].strip().lower(),
                            due_date=parse_flexible_date(m["due_date"]),
                        )
                        for m in g["milestones"]
                    ],
                )
                for g in item["goals"]
            ]
            self.roadmaps[sid] = Roadmap(
                student_id=sid,
                updated_at=parse_flexible_date(item["updated_at"]),
                goals=goals,
            )

        # Deduplicate sessions by session_id (e.g. S057 appears twice in raw data)
        self.sessions = {}
        for item in self._read_json("sessions.json"):
            session_id = normalize_id(item["session_id"])
            if session_id in self.sessions:
                continue
            self.sessions[session_id] = Session(
                session_id=session_id,
                student_id=normalize_id(item["student_id"]),
                mentor_id=normalize_id(item["mentor_id"]),
                mentor_name=normalize_whitespace(item["mentor_name"]),
                type=item["type"].strip(),
                start=parse_iso_datetime(item["start"], self.tz),
                duration_min=item["duration_min"],
                status=item["status"].strip().lower(),
                internal_note=empty_to_none(item.get("internal_note")),
                summary_for_family=empty_to_none(item.get("summary_for_family")),
            )

        self.progress_logs = [
            ProgressLog(
                log_id=normalize_id(item["log_id"]),
                student_id=normalize_id(item["student_id"]),
                date=parse_flexible_date(item["date"]),
                text=item["text"].strip(),
                logged_by=normalize_id(item["logged_by"]),
            )
            for item in self._read_json("progress_logs.json")
        ]

        raw_faqs = [
            FAQ(
                faq_id=normalize_id(item["faq_id"]),
                question=normalize_whitespace(item["question"]),
                answer=item["answer"].strip(),
                category=item["category"].strip().lower(),
                updated_at=parse_flexible_date(item["updated_at"]),
                audience=item["audience"].strip().lower(),
            )
            for item in self._read_json("faqs.json")
        ]
        self._mark_superseded_faqs(raw_faqs)
        self.faqs = raw_faqs

        self.rescheduled_history = {}
        self.tasks = []
        self.feedbacks = []
        self._task_seq = 0
        self._feedback_seq = 0

    @staticmethod
    def _mark_superseded_faqs(faqs: list[FAQ]) -> None:
        """Link older FAQs that share the exact same question to the newest entry."""
        by_question: dict[str, list[FAQ]] = {}
        for faq in faqs:
            key = faq.question.casefold()
            by_question.setdefault(key, []).append(faq)

        for group in by_question.values():
            if len(group) < 2:
                continue
            newest = max(group, key=lambda f: (f.updated_at, f.faq_id))
            for faq in group:
                if faq.faq_id != newest.faq_id:
                    faq.superseded_by = newest.faq_id

    def reset(self) -> None:
        """Restore initial dataset state and clear actions_log.jsonl."""
        self.load()
        if self.actions_log_path.exists():
            self.actions_log_path.unlink()

    def next_task_id(self) -> str:
        self._task_seq += 1
        return f"T-{self._task_seq:04d}"

    def next_feedback_id(self) -> str:
        self._feedback_seq += 1
        return f"FB-{self._feedback_seq:04d}"

    def append_action_log(self, entry: dict[str, Any]) -> None:
        """Append a JSON line to actions_log.jsonl for a successful mutation tool call."""
        self.actions_log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.actions_log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
