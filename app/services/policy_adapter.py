"""Policy adapter interface and shared result types for decision evaluation."""

from enum import StrEnum
from typing import Any, Protocol
from uuid import UUID

from pydantic import BaseModel, Field
from sqlmodel import Session

from app.schemas.enrollment_decision import DecisionClarificationItem, NormalizedIntakePayload


class PolicyBackend(StrEnum):
    """Policy execution backend choices."""

    PYTHON = "python"
    JSONLOGIC = "jsonlogic"
    OPA = "opa"


class PolicyEvaluationResult(BaseModel):
    """Backend-agnostic result from policy evaluation."""

    derived_subject_ids: list[UUID] = Field(default_factory=list)
    defaults_applied: dict[str, Any] = Field(default_factory=dict)
    missing_fields: list[str] = Field(default_factory=list)
    clarification_items: list[DecisionClarificationItem] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    commit_allowed: bool = False
    applied_rule_codes: list[str] = Field(default_factory=list)


class PolicyAdapter(Protocol):
    """Contract for pluggable policy adapter implementations."""

    backend: PolicyBackend

    def evaluate(
        self,
        session: Session,
        normalized_payload: NormalizedIntakePayload,
    ) -> PolicyEvaluationResult:
        """Execute deterministic policy logic for a normalized payload."""
