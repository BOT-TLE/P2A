"""Schemas for natural-language extraction and orchestration."""

from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field

from app.schemas.enrollment_decision import DecisionClarificationItem, NormalizedIntakePayload


class StudentIntakeExtraction(BaseModel):
    """Schema-first extraction result produced from a natural-language prompt."""

    student_name: str | None = None
    grade: int | None = Field(default=None, ge=1, le=12)
    academic_year_code: str | None = None
    writing_instrument: str | None = None
    stream_code: str | None = None
    elective_choices: list[str] = Field(default_factory=list)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    is_ambiguous: bool = False
    ambiguity_reason: str | None = None
    unknown_fields: list[str] = Field(default_factory=list)


class NaturalLanguageIntakeRequest(BaseModel):
    """Natural-language intake request for orchestration endpoint."""

    prompt: str = Field(min_length=1, max_length=2000)
    auto_commit: bool = False
    session_id: UUID | None = None
    clarification_answers: dict[str, Any] = Field(default_factory=dict)


class NaturalLanguageIntakeResponse(BaseModel):
    """Natural-language orchestration result for API clients."""

    extraction: StudentIntakeExtraction
    session_id: UUID | None = None
    normalized_payload: NormalizedIntakePayload | None = None
    clarification_items: list[DecisionClarificationItem] = Field(default_factory=list)
    commit_allowed: bool = False
    committed: bool = False
    student_id: UUID | None = None
    enrollment_id: UUID | None = None
    warnings: list[str] = Field(default_factory=list)
    defaults_applied: dict[str, Any] = Field(default_factory=dict)
    applied_rule_codes: list[str] = Field(default_factory=list)
    message: str
