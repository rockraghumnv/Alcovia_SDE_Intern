"""Domain models and HTTP envelope schemas for the Alcovia tool service."""

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

Role = Literal["teen", "parent", "coach"]
ErrorCode = Literal["forbidden", "not_found", "invalid_request", "needs_clarification"]


class ToolRequest(BaseModel):
    """Standard request envelope for POST /tools/<tool_name>."""

    caller_id: str
    role: str
    args: dict[str, Any] = Field(default_factory=dict)

    @field_validator("args", mode="before")
    @classmethod
    def _coerce_null_args(cls, value: Any) -> Any:
        return {} if value is None else value


class ToolError(BaseModel):
    """Structured error returned when a tool call fails or is refused."""

    code: ErrorCode
    message: str


class ToolResponse(BaseModel):
    """Standard response envelope for all tool endpoints."""

    ok: bool
    data: dict[str, Any] | None = None
    error: ToolError | None = None

    @classmethod
    def success(cls, data: dict[str, Any]) -> "ToolResponse":
        return cls(ok=True, data=data)

    @classmethod
    def failure(cls, code: ErrorCode, message: str) -> "ToolResponse":
        return cls(ok=False, error=ToolError(code=code, message=message))


class MetaInfo(BaseModel):
    """Simulated clock metadata from data/meta.json."""

    now: datetime
    timezone: str


class Student(BaseModel):
    """Normalized student record."""

    student_id: str
    name: str
    grade: int
    coach_id: str
    parent_ids: list[str]
    status: str
    joined_on: date
    phone: str


class Parent(BaseModel):
    """Parent record linked to one or more students."""

    parent_id: str
    name: str
    student_ids: list[str]
    phone: str
    email: str


class Coach(BaseModel):
    """Guidance coach record linked to assigned students."""

    coach_id: str
    name: str
    email: str
    student_ids: list[str]


class Milestone(BaseModel):
    """Individual milestone within a student's roadmap goal."""

    milestone_id: str
    title: str
    status: str
    due_date: date


class Goal(BaseModel):
    """Roadmap goal grouping related milestones."""

    goal_id: str
    title: str
    milestones: list[Milestone]


class Roadmap(BaseModel):
    """Student's personal roadmap."""

    student_id: str
    updated_at: date
    goals: list[Goal]


class Session(BaseModel):
    """Mentor or check-in session record normalized to the program timezone."""

    session_id: str
    student_id: str
    mentor_id: str
    mentor_name: str
    type: str
    start: datetime
    duration_min: int
    status: str
    internal_note: str | None = None
    summary_for_family: str | None = None


class ProgressLog(BaseModel):
    """Normalized dated progress entry for a student."""

    log_id: str
    student_id: str
    date: date
    text: str
    logged_by: str


class FAQ(BaseModel):
    """FAQ entry with audience scoping and optional supersession link."""

    faq_id: str
    question: str
    answer: str
    category: str
    updated_at: date
    audience: str
    superseded_by: str | None = None


class CoachTask(BaseModel):
    """Escalation task created for a student's coach."""

    task_id: str
    student_id: str
    coach_id: str
    reason: str
    summary: str
    created_at: datetime


class FeedbackRecord(BaseModel):
    """Feedback or complaint recorded for a student."""

    feedback_id: str
    student_id: str
    text: str
    created_at: datetime
