"""OPA policy adapter runtime with deterministic compatibility fallback."""

from __future__ import annotations

from sqlmodel import Session

from app.schemas.enrollment_decision import NormalizedIntakePayload
from app.services.policy_adapter import PolicyAdapter, PolicyBackend, PolicyEvaluationResult
from app.services.python_policy_adapter import PythonPolicyAdapter


class OpaPolicyAdapter(PolicyAdapter):
    """Adapter entrypoint for OPA policy runtime.

    This phase does not yet spin up an OPA server or store rego policy bundles.
    The adapter remains pluggable and executes deterministic Python rules as
    a safe compatibility path.
    """

    backend = PolicyBackend.OPA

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
            "Policy backend 'opa' is running in compatibility mode with deterministic python rules."
        )
        return result
