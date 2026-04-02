"""API request/response schemas for intake workflow endpoints."""

from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field

from app.schemas.enrollment_decision import DecisionClarificationItem, NormalizedIntakePayload, StudentIntakePayload


class IntakeAnalyzeResponse(BaseModel):
    """Response payload for intake analyze/clarify endpoints."""

    session_id: UUID
    normalized_payload: NormalizedIntakePayload
    clarification_items: list[DecisionClarificationItem] = Field(default_factory=list)
    commit_allowed: bool
    missing_fields: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    defaults_applied: dict[str, Any] = Field(default_factory=dict)
    applied_rule_codes: list[str] = Field(default_factory=list)


class IntakeClarifyRequest(BaseModel):
    """Request payload for applying clarification answers."""

    session_id: UUID
    answers: dict[str, Any] = Field(default_factory=dict)


class IntakeCommitRequest(BaseModel):
    """Request payload for committing a session."""

    session_id: UUID


class IntakeCommitResponse(BaseModel):
    """Response payload for intake commit endpoint."""

    session_id: UUID
    commit_allowed: bool
    committed: bool
    student_id: UUID | None = None
    enrollment_id: UUID | None = None
    subject_ids: list[UUID] = Field(default_factory=list)
    clarification_items: list[DecisionClarificationItem] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class IntakeAnalyzeRequest(StudentIntakePayload):
    """Alias model for analyze endpoint readability."""


class IntakePreviewRequest(BaseModel):
    """Request payload for generating read-only write preview."""

    session_id: UUID


class WritePlanFieldChange(BaseModel):
    """Before/after change detail for a specific field in a table plan item."""

    field_name: str
    before: Any | None = None
    after: Any | None = None


class TableWritePlanItem(BaseModel):
    """Preview of planned write operation for a single table."""

    table_name: str
    operation: str
    key_identifier: str | None = None
    field_changes: list[WritePlanFieldChange] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class IntakePreviewResponse(BaseModel):
    """Read-only deterministic preview of what commit would attempt to write."""

    session_id: UUID
    commit_allowed: bool
    normalized_payload: NormalizedIntakePayload
    defaults_applied: dict[str, Any] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)
    applied_rule_codes: list[str] = Field(default_factory=list)
    derived_subject_ids: list[UUID] = Field(default_factory=list)
    clarification_items: list[DecisionClarificationItem] = Field(default_factory=list)
    clarification_answers_used: dict[str, Any] = Field(default_factory=dict)
    table_plans: list[TableWritePlanItem] = Field(default_factory=list)
    tables_touched: list[str] = Field(default_factory=list)
