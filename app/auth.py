"""Centralized caller authentication and student/session privacy enforcement."""

from __future__ import annotations

from dataclasses import dataclass

from app.errors import ToolCallError
from app.models import Role, Session, Student
from app.store import DataStore, normalize_id

VALID_ROLES: tuple[Role, ...] = ("teen", "parent", "coach")


@dataclass(frozen=True)
class CallerContext:
    """Verified identity and student scope of the caller making a tool request."""

    caller_id: str
    role: Role
    allowed_student_ids: frozenset[str]


def authenticate_caller(store: DataStore, caller_id: str, role: str) -> CallerContext:
    """Verify caller_id exists for the claimed role and compute allowed student scope."""
    cleaned_role = role.strip().lower()
    if cleaned_role not in VALID_ROLES:
        raise ToolCallError(
            "invalid_request",
            f"Invalid role {role!r}. Must be one of: teen, parent, coach.",
        )
    verified_role: Role = cleaned_role  # type: ignore[assignment]

    if not caller_id.strip():
        raise ToolCallError("invalid_request", "caller_id must be a non-empty string.")
    normalized_caller_id = normalize_id(caller_id)

    if verified_role == "teen":
        if normalized_caller_id not in store.students:
            raise ToolCallError(
                "forbidden",
                f"Caller {normalized_caller_id!r} is not recognized for role 'teen'.",
            )
        return CallerContext(
            caller_id=normalized_caller_id,
            role="teen",
            allowed_student_ids=frozenset({normalized_caller_id}),
        )

    if verified_role == "parent":
        parent = store.parents.get(normalized_caller_id)
        if parent is None:
            raise ToolCallError(
                "forbidden",
                f"Caller {normalized_caller_id!r} is not recognized for role 'parent'.",
            )
        return CallerContext(
            caller_id=normalized_caller_id,
            role="parent",
            allowed_student_ids=frozenset(parent.student_ids),
        )

    coach = store.coaches.get(normalized_caller_id)
    if coach is None:
        raise ToolCallError(
            "forbidden",
            f"Caller {normalized_caller_id!r} is not recognized for role 'coach'.",
        )
    return CallerContext(
        caller_id=normalized_caller_id,
        role="coach",
        allowed_student_ids=frozenset(coach.student_ids),
    )


def authorize_student(store: DataStore, caller: CallerContext, student_id: str) -> Student:
    """Ensure caller is allowed to access/act for student_id before looking up details."""
    if not student_id.strip():
        raise ToolCallError("invalid_request", "student_id must be a non-empty string.")
    normalized_sid = normalize_id(student_id)

    # Check authorization BEFORE student existence to prevent ID enumeration leaks.
    if normalized_sid not in caller.allowed_student_ids:
        raise ToolCallError(
            "forbidden",
            f"Caller {caller.caller_id} ({caller.role}) is not allowed to access student {normalized_sid}.",
        )

    student = store.students.get(normalized_sid)
    if student is None:
        raise ToolCallError("not_found", f"Student {normalized_sid} was not found.")
    return student


def authorize_session(
    store: DataStore,
    caller: CallerContext,
    session_id: str,
) -> tuple[Session, Student]:
    """Look up a session and enforce caller authorization on its student."""
    if not session_id.strip():
        raise ToolCallError("invalid_request", "session_id must be a non-empty string.")
    normalized_session_id = normalize_id(session_id)

    session = store.sessions.get(normalized_session_id)
    if session is None:
        raise ToolCallError("not_found", f"Session {normalized_session_id} was not found.")

    if session.student_id not in caller.allowed_student_ids:
        raise ToolCallError(
            "forbidden",
            f"Caller {caller.caller_id} ({caller.role}) is not allowed to access session {normalized_session_id}.",
        )

    student = store.students.get(session.student_id)
    if student is None:
        raise ToolCallError("not_found", f"Student {session.student_id} was not found.")
    return session, student
