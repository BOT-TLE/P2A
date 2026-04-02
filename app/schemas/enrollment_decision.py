"""Typed request and response schemas for deterministic enrollment decisions."""

from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field


class StudentIntakePayload(BaseModel):
    """Structured intake payload used by deterministic policy evaluation."""

    student_name: str = Field(min_length=1, max_length=120)
    grade: int = Field(ge=1, le=12)
    academic_year_code: str = Field(min_length=1, max_length=16)
    writing_instrument: str | None = Field(default=None, max_length=32)
    stream_code: str | None = Field(default=None, max_length=32)
    elective_choices: list[str] = Field(default_factory=list)


class NormalizedIntakePayload(BaseModel):
    """Normalized form of the intake payload used by downstream decision logic."""

    student_name: str
    grade: int
    academic_year_code: str
    writing_instrument: str | None
    stream_code: str | None
    elective_choices: list[str] = Field(default_factory=list)


class DecisionClarificationItem(BaseModel):
    """Clarification item generated when deterministic logic requires user input."""

    field_key: str
    question_text: str
    allowed_options: list[str] = Field(default_factory=list)
    default_value: Any | None = None


class EnrollmentDecision(BaseModel):
    """Outcome of deterministic policy evaluation for a structured intake payload."""

    normalized_payload: NormalizedIntakePayload
    normalized_grade: int
    normalized_stream_code: str | None
    derived_subject_ids: list[UUID] = Field(default_factory=list)
    defaults_applied: dict[str, Any] = Field(default_factory=dict)
    missing_fields: list[str] = Field(default_factory=list)
    clarification_items: list[DecisionClarificationItem] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    commit_allowed: bool
    applied_rule_codes: list[str] = Field(default_factory=list)
