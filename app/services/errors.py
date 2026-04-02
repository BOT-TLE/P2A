"""Domain error types for deterministic intake workflow and UI diagnostics."""

from __future__ import annotations

from typing import Any
from uuid import UUID


class WorkflowServiceError(Exception):
    """Base error carrying structured metadata for controlled UI/API handling."""

    def __init__(
        self,
        message: str,
        *,
        stage: str,
        session_id: UUID | None = None,
        retry_safe: bool = True,
        business_tables_written: bool = False,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.stage = stage
        self.session_id = session_id
        self.retry_safe = retry_safe
        self.business_tables_written = business_tables_written
        self.details = details or {}


class WorkflowValidationError(WorkflowServiceError):
    """Raised when structured payload or clarification values are invalid."""


class WorkflowReferenceError(WorkflowServiceError):
    """Raised when deterministic reference lookups cannot be resolved."""


class WorkflowPreviewError(WorkflowServiceError):
    """Raised when read-only preview generation fails."""


class WorkflowSessionStateError(WorkflowServiceError):
    """Raised when persisted intake session payload/state is inconsistent."""


class WorkflowCommitError(WorkflowServiceError):
    """Raised when commit transaction fails after deterministic validation."""
