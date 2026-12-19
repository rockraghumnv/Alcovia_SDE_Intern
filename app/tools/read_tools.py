"""Read tools for student profiles, roadmaps, sessions, and progress logs."""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.auth import CallerContext, authorize_student
from app.errors import ToolCallError
from app.models import Session
from app.store import DataStore, empty_to_none, normalize_whitespace
from app.tools import ToolRegistry, ToolSpec


class ListStudentsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(
        default=None,
        description="Optional case-insensitive partial or full student name filter.",
    )


class GetRoadmapArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    student_id: str = Field(
        description="Unique student ID (e.g. 'ST001').",
    )


class ListSessionsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    student_id: str = Field(
        description="Unique student ID (e.g. 'ST001').",
    )
    status: Literal["upcoming", "past"] | None = Field(
        default=None,
        description="Filter by 'upcoming' or 'past' relative to current program time; omit for all sessions.",
    )


class GetProgressArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    student_id: str = Field(
        description="Unique student ID (e.g. 'ST012').",
    )
    from_date: str | None = Field(
        default=None,
        alias="from",
        description="Optional inclusive start date in YYYY-MM-DD format.",
    )
    to_date: str | None = Field(
        default=None,
        alias="to",
        description="Optional inclusive end date in YYYY-MM-DD format.",
    )


def serialize_session_for_caller(session: Session) -> dict[str, Any]:
    """Project safe public session fields, omitting internal_note and mentor_id."""
    return {
        "session_id": session.session_id,
        "student_id": session.student_id,
        "type": session.type,
        "mentor_name": session.mentor_name,
        "start": session.start.isoformat(),
        "duration_min": session.duration_min,
        "status": session.status,
        "summary": session.summary_for_family,
    }


def _parse_api_date(value: str, field_name: str) -> date:
    cleaned = value.strip()
    try:
        return date.fromisoformat(cleaned)
    except ValueError as exc:
        raise ToolCallError(
            "invalid_request",
            f"Invalid '{field_name}' date {value!r}; expected YYYY-MM-DD.",
        ) from exc


def handle_list_students(
    store: DataStore,
    caller: CallerContext,
    args: ListStudentsArgs,
) -> dict[str, Any]:
    name_filter = empty_to_none(args.name)
    needle = normalize_whitespace(name_filter).casefold() if name_filter else None

    students = []
    for student_id in sorted(caller.allowed_student_ids):
        student = store.students.get(student_id)
        if student is None:
            continue
        if needle and needle not in student.name.casefold():
            continue
        students.append(
            {
                "student_id": student.student_id,
                "name": student.name,
                "grade": student.grade,
                "coach_id": student.coach_id,
                "status": student.status,
            }
        )
    return {"students": students}


def handle_get_roadmap(
    store: DataStore,
    caller: CallerContext,
    args: GetRoadmapArgs,
) -> dict[str, Any]:
    student = authorize_student(store, caller, args.student_id)
    roadmap = store.roadmaps.get(student.student_id)
    if roadmap is None:
        raise ToolCallError(
            "not_found",
            f"No roadmap exists yet for student {student.student_id}.",
        )

    return {
        "student_id": roadmap.student_id,
        "updated_at": roadmap.updated_at.isoformat(),
        "goals": [
            {
                "goal_id": goal.goal_id,
                "title": goal.title,
                "milestones": [
                    {
                        "milestone_id": m.milestone_id,
                        "title": m.title,
                        "status": m.status,
                        "due_date": m.due_date.isoformat(),
                    }
                    for m in goal.milestones
                ],
            }
            for goal in roadmap.goals
        ],
    }


def handle_list_sessions(
    store: DataStore,
    caller: CallerContext,
    args: ListSessionsArgs,
) -> dict[str, Any]:
    student = authorize_student(store, caller, args.student_id)
    now = store.meta.now

    matching: list[Session] = []
    for session in store.sessions.values():
        if session.student_id != student.student_id:
            continue
        if args.status == "upcoming":
            if session.start < now or session.status != "scheduled":
                continue
        elif args.status == "past":
            if session.start >= now:
                continue
        matching.append(session)

    matching.sort(key=lambda s: (s.start, s.session_id))
    return {"sessions": [serialize_session_for_caller(s) for s in matching]}


def handle_get_progress(
    store: DataStore,
    caller: CallerContext,
    args: GetProgressArgs,
) -> dict[str, Any]:
    student = authorize_student(store, caller, args.student_id)

    start_date = _parse_api_date(args.from_date, "from") if args.from_date is not None else None
    end_date = _parse_api_date(args.to_date, "to") if args.to_date is not None else None

    if start_date and end_date and start_date > end_date:
        raise ToolCallError(
            "invalid_request",
            f"Invalid date range: 'from' ({start_date.isoformat()}) is after 'to' ({end_date.isoformat()}).",
        )

    entries = [
        log
        for log in store.progress_logs
        if log.student_id == student.student_id
        and (start_date is None or log.date >= start_date)
        and (end_date is None or log.date <= end_date)
    ]
    entries.sort(key=lambda log: (log.date, log.log_id))

    return {
        "entries": [
            {
                "log_id": log.log_id,
                "student_id": log.student_id,
                "date": log.date.isoformat(),
                "text": log.text,
            }
            for log in entries
        ]
    }


def register_read_tools(registry: ToolRegistry) -> None:
    """Register the four student-data read tools."""
    registry.register(
        ToolSpec(
            name="list_students",
            description=(
                "List students the authenticated caller is allowed to view or act for "
                "(self for a teen, linked children for a parent, assigned students for a coach). "
                "Call this first when you do not yet know `student_id`, or to check if a name "
                "matches multiple students—ask the user to clarify before acting on a match. "
                "Optionally filter by `name` (case-insensitive substring). Returns `{students}` "
                "with `student_id`, `name`, `grade`, `coach_id`, and `status`; returns an empty list "
                "if no authorized student matches, or `forbidden` if caller authentication fails."
            ),
            args_model=ListStudentsArgs,
            handler=handle_list_students,
        )
    )
    registry.register(
        ToolSpec(
            name="get_roadmap",
            description=(
                "Get a student's personal roadmap goals and milestones (status: `done`, "
                "`in_progress`, or `not_started`, plus `due_date`). Call when asked about goals, "
                "remaining work, or milestones. Requires an authorized `student_id`. Returns "
                "`not_found` if the student has no roadmap yet (do not guess or invent goals) "
                "and `forbidden` if the caller is not allowed to access this student."
            ),
            args_model=GetRoadmapArgs,
            handler=handle_get_roadmap,
        )
    )
    registry.register(
        ToolSpec(
            name="list_sessions",
            description=(
                "List mentor sessions for an authorized `student_id`, sorted earliest first. "
                "Pass `status='upcoming'` for future scheduled sessions only, `status='past'` for "
                "sessions earlier than current program time, or omit `status` for full session "
                "history including cancelled sessions. Never report cancelled sessions as upcoming. "
                "Timestamps use Asia/Kolkata (+05:30). Errors: `forbidden` (unauthorized student), "
                "`invalid_request` (invalid `status` filter)."
            ),
            args_model=ListSessionsArgs,
            handler=handle_list_sessions,
        )
    )
    registry.register(
        ToolSpec(
            name="get_progress",
            description=(
                "Get dated coach progress log entries for an authorized `student_id`, sorted "
                "earliest first. Optionally filter with inclusive `from` and `to` dates in strict "
                "`YYYY-MM-DD` format (e.g., `'2026-11-01'`). Returns `{entries}` (empty list if "
                "none match). Errors: `invalid_request` (bad date format or `from > to`), "
                "`forbidden` (unauthorized student)."
            ),
            args_model=GetProgressArgs,
            handler=handle_get_progress,
        )
    )
