"""Action tools that mutate state and append audit entries to actions_log.jsonl."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.auth import CallerContext, authorize_session, authorize_student
from app.errors import ToolCallError
from app.models import CoachTask, FeedbackRecord, Session
from app.store import DataStore, empty_to_none, normalize_whitespace, parse_iso_datetime
from app.tools import ToolRegistry, ToolSpec
from app.tools.read_tools import serialize_session_for_caller

MIN_RESCHEDULE_NOTICE = timedelta(hours=12)
MAX_RESCHEDULES_PER_MONTH = 3


class RescheduleSessionArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(
        description="Unique session ID to reschedule (e.g. 'S005').",
    )
    new_datetime: str = Field(
        description="New start timestamp in ISO-8601 format with timezone offset (e.g. '2026-12-28T17:30:00+05:30').",
    )


class EscalateToCoachArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    student_id: str = Field(
        description="Unique student ID (e.g. 'ST009').",
    )
    reason: str = Field(
        description="Short category or reason for escalation (e.g. 'mentor_change', 'schedule_conflict', 'pause_request').",
    )
    summary: str = Field(
        description="Clear summary of the issue and context for the coach.",
    )


class LogFeedbackArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    student_id: str = Field(
        description="Unique student ID (e.g. 'ST010').",
    )
    text: str = Field(
        description="Feedback or complaint text from the teen, parent, or coach.",
    )


def _is_winter_break(day: date) -> bool:
    """Return True if day falls within the winter break (30 Dec to 3 Jan inclusive)."""
    return (day.month == 12 and day.day >= 30) or (day.month == 1 and day.day <= 3)


def _intervals_overlap(
    start_a: datetime,
    dur_a_min: int,
    start_b: datetime,
    dur_b_min: int,
) -> bool:
    end_a = start_a + timedelta(minutes=dur_a_min)
    end_b = start_b + timedelta(minutes=dur_b_min)
    return start_a < end_b and end_a > start_b


def _find_schedule_conflict(
    store: DataStore,
    moving_session: Session,
    new_start: datetime,
) -> Session | None:
    """Check whether moving_session overlaps another scheduled session for the same student or mentor."""
    for other in store.sessions.values():
        if other.session_id == moving_session.session_id:
            continue
        if other.status != "scheduled":
            continue
        same_student = other.student_id == moving_session.student_id
        same_mentor = other.mentor_id == moving_session.mentor_id
        if not (same_student or same_mentor):
            continue
        if _intervals_overlap(new_start, moving_session.duration_min, other.start, other.duration_min):
            return other
    return None


def handle_reschedule_session(
    store: DataStore,
    caller: CallerContext,
    args: RescheduleSessionArgs,
) -> dict[str, Any]:
    session, student = authorize_session(store, caller, args.session_id)
    now = store.meta.now

    try:
        new_start = parse_iso_datetime(args.new_datetime, store.tz)
    except ValueError as exc:
        raise ToolCallError(
            "invalid_request",
            (
                f"Invalid 'new_datetime' {args.new_datetime!r}; expected an ISO-8601 "
                "datetime with timezone offset (e.g. '2026-12-28T17:30:00+05:30')."
            ),
        ) from exc

    if student.status != "active":
        raise ToolCallError(
            "invalid_request",
            f"Cannot reschedule a session while student {student.student_id} has status '{student.status}'.",
        )

    if session.status != "scheduled":
        raise ToolCallError(
            "invalid_request",
            f"Session {session.session_id} has status '{session.status}' and cannot be rescheduled.",
        )

    if session.start <= now:
        raise ToolCallError(
            "invalid_request",
            f"Session {session.session_id} is already in the past and cannot be rescheduled.",
        )

    if session.start - now < MIN_RESCHEDULE_NOTICE:
        raise ToolCallError(
            "invalid_request",
            (
                f"Session {session.session_id} starts within 12 hours ({session.start.isoformat()}); "
                "rescheduling requires at least 12 hours' notice."
            ),
        )

    month_key = (now.year, now.month)
    monthly_count = sum(
        1
        for ts in store.rescheduled_history.get(student.student_id, [])
        if (ts.year, ts.month) == month_key
    )
    if monthly_count >= MAX_RESCHEDULES_PER_MONTH:
        raise ToolCallError(
            "invalid_request",
            f"Student {student.student_id} has reached the limit of {MAX_RESCHEDULES_PER_MONTH} reschedules this month.",
        )

    if new_start <= now:
        raise ToolCallError(
            "invalid_request",
            f"Cannot reschedule session {session.session_id} to a past or current time ({new_start.isoformat()}).",
        )

    if new_start == session.start:
        raise ToolCallError(
            "invalid_request",
            f"New datetime ({new_start.isoformat()}) is already the scheduled time for session {session.session_id}.",
        )

    new_end_last_sec = new_start + timedelta(minutes=session.duration_min) - timedelta(seconds=1)
    if _is_winter_break(new_start.date()) or _is_winter_break(new_end_last_sec.date()):
        raise ToolCallError(
            "invalid_request",
            "Cannot reschedule during the winter break (30 December to 3 January).",
        )

    conflict = _find_schedule_conflict(store, session, new_start)
    if conflict is not None:
        raise ToolCallError(
            "invalid_request",
            (
                f"New time {new_start.isoformat()} conflicts with scheduled session "
                f"{conflict.session_id} ({conflict.start.isoformat()})."
            ),
        )

    old_start = session.start
    session.start = new_start
    store.rescheduled_history.setdefault(student.student_id, []).append(now)

    store.append_action_log(
        {
            "timestamp": now.isoformat(),
            "tool": "reschedule_session",
            "caller_id": caller.caller_id,
            "role": caller.role,
            "student_id": student.student_id,
            "session_id": session.session_id,
            "old_start": old_start.isoformat(),
            "new_start": new_start.isoformat(),
        }
    )

    return {"session": serialize_session_for_caller(session)}


def handle_escalate_to_coach(
    store: DataStore,
    caller: CallerContext,
    args: EscalateToCoachArgs,
) -> dict[str, Any]:
    student = authorize_student(store, caller, args.student_id)

    cleaned_reason = empty_to_none(args.reason)
    if cleaned_reason is None:
        raise ToolCallError("invalid_request", "reason must be a non-empty string.")
    cleaned_reason = normalize_whitespace(cleaned_reason)

    cleaned_summary = empty_to_none(args.summary)
    if cleaned_summary is None:
        raise ToolCallError("invalid_request", "summary must be a non-empty string.")

    task = CoachTask(
        task_id=store.next_task_id(),
        student_id=student.student_id,
        coach_id=student.coach_id,
        reason=cleaned_reason,
        summary=cleaned_summary,
        created_at=store.meta.now,
    )
    store.tasks.append(task)

    store.append_action_log(
        {
            "timestamp": store.meta.now.isoformat(),
            "tool": "escalate_to_coach",
            "caller_id": caller.caller_id,
            "role": caller.role,
            "task_id": task.task_id,
            "student_id": task.student_id,
            "coach_id": task.coach_id,
            "reason": task.reason,
            "summary": task.summary,
        }
    )

    return {
        "task": {
            "task_id": task.task_id,
            "student_id": task.student_id,
            "coach_id": task.coach_id,
            "reason": task.reason,
        }
    }


def handle_log_feedback(
    store: DataStore,
    caller: CallerContext,
    args: LogFeedbackArgs,
) -> dict[str, Any]:
    student = authorize_student(store, caller, args.student_id)

    cleaned_text = empty_to_none(args.text)
    if cleaned_text is None:
        raise ToolCallError("invalid_request", "text must be a non-empty string.")

    feedback = FeedbackRecord(
        feedback_id=store.next_feedback_id(),
        student_id=student.student_id,
        text=cleaned_text,
        created_at=store.meta.now,
    )
    store.feedbacks.append(feedback)

    store.append_action_log(
        {
            "timestamp": store.meta.now.isoformat(),
            "tool": "log_feedback",
            "caller_id": caller.caller_id,
            "role": caller.role,
            "feedback_id": feedback.feedback_id,
            "student_id": feedback.student_id,
            "text": feedback.text,
        }
    )

    return {
        "feedback": {
            "feedback_id": feedback.feedback_id,
            "student_id": feedback.student_id,
        }
    }


def register_action_tools(registry: ToolRegistry) -> None:
    """Register the three state-mutating action tools."""
    registry.register(
        ToolSpec(
            name="reschedule_session",
            description=(
                "Move an upcoming `scheduled` session to `new_datetime` (ISO-8601 with timezone "
                "offset, e.g. `'2026-12-28T17:30:00+05:30'` or `'Z'`). Call `list_sessions` first "
                "to confirm `session_id` and current schedule. Refuses with `invalid_request` when "
                "the student is `paused`, the session is past/completed/cancelled, notice is under "
                "12 hours, the student already used 3 reschedules this month, `new_datetime` is not "
                "in the future, the slot touches winter break (Dec 30–Jan 3), or it overlaps another "
                "scheduled session for the student or mentor. Returns `{session}` on success, "
                "`not_found` if `session_id` does not exist, `forbidden` if unauthorized."
            ),
            args_model=RescheduleSessionArgs,
            handler=handle_reschedule_session,
        )
    )
    registry.register(
        ToolSpec(
            name="escalate_to_coach",
            description=(
                "Create a follow-up task routed automatically to the student's assigned guidance "
                "coach (e.g., mentor change requests, pause requests, recurring schedule clashes, "
                "billing or sensitive concerns). Pass `student_id`, a concise `reason` label "
                "(e.g. `'mentor_change'`, `'pause_request'`, `'schedule_conflict'`), and a clear "
                "`summary` of the request. Returns `{task}` with `task_id`, `student_id`, "
                "`coach_id`, and `reason`. Errors: `forbidden` (unauthorized student), "
                "`invalid_request` (blank `reason` or `summary`)."
            ),
            args_model=EscalateToCoachArgs,
            handler=handle_escalate_to_coach,
        )
    )
    registry.register(
        ToolSpec(
            name="log_feedback",
            description=(
                "Record program feedback or a complaint for an authorized `student_id`. Pass "
                "the feedback content in `text`. Returns `{feedback}` with `feedback_id` and "
                "`student_id`. Errors: `forbidden` (unauthorized student), `invalid_request` "
                "(blank `text`)."
            ),
            args_model=LogFeedbackArgs,
            handler=handle_log_feedback,
        )
    )
