"""JSON Logic policy adapter runtime with deterministic compatibility fallback."""

from __future__ import annotations

from sqlmodel import Session

from app.schemas.enrollment_decision import NormalizedIntakePayload
from app.services.policy_adapter import PolicyAdapter, PolicyBackend, PolicyEvaluationResult
from app.services.python_policy_adapter import PythonPolicyAdapter


class JsonLogicPolicyAdapter(PolicyAdapter):
    """Adapter entrypoint for JSON Logic policy runtime.

    This project does not yet persist full JSON Logic expressions in rule rows.
    Until those expressions are introduced, this adapter executes deterministic
    Python policy logic while surfacing a compatibility warning.
    """

    backend = PolicyBackend.JSONLOGIC

    def __init__(self, fallback_adapter: PolicyAdapter | None = None) -> None:
        """Initialize adapter with deterministic fallback backend."""

        self._fallback_adapter = fallback_adapter or PythonPolicyAdapter()

    def evaluate(
        self,
        session: Session,
        normalized_payload: NormalizedIntakePayload,
    ) -> PolicyEvaluationResult:
        """Evaluate policy using compatibility fallback while exposing backend identity."""

        result = self._fallback_adapter.evaluate(session, normalized_payload)
        result.warnings.append(
            "Policy backend 'jsonlogic' is running in compatibility mode with deterministic python rules."
        )
        return result
