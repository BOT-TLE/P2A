"""Deterministic enrollment decision service for structured intake payloads."""

import re

from sqlmodel import Session

from app.schemas.enrollment_decision import EnrollmentDecision, NormalizedIntakePayload, StudentIntakePayload
from app.services.jsonlogic_policy_adapter import JsonLogicPolicyAdapter
from app.services.opa_policy_adapter import OpaPolicyAdapter
from app.services.policy_adapter import PolicyAdapter, PolicyBackend
from app.services.python_policy_adapter import PythonPolicyAdapter


_WHITESPACE_PATTERN = re.compile(r"\s+")
_YEAR_CODE_PATTERN = re.compile(r"^(?P<start>\d{4})[-/](?P<end>\d{2,4})$")
_ALLOWED_WRITING_INSTRUMENTS = {"pen", "pencil"}
_STREAM_SYNONYMS = {
    "ARTS": "HUMANITIES",
    "HUMANITY": "HUMANITIES",
    "COM": "COMMERCE",
    "SCIENCE_MATH": "PCM",
    "SCIENCE_MATHS": "PCM",
    "SCIENCE_BIO": "PCMB",
    "SCIENCE_BIOLOGY": "PCMB",
}


def _normalize_text(raw_value: str | None) -> str | None:
    """Normalize free-text values by trimming and collapsing whitespace."""

    if raw_value is None:
        return None

    normalized = _WHITESPACE_PATTERN.sub(" ", raw_value.strip())
    return normalized or None


class EnrollmentDecisionService:
    """Service responsible for deterministic enrollment intake decisions."""

    def __init__(self, policy_adapter: PolicyAdapter | None = None) -> None:
        """Initialize service with a pluggable policy adapter implementation."""

        self.policy_adapter = policy_adapter or PythonPolicyAdapter()

    @classmethod
    def from_backend(cls, backend: PolicyBackend) -> "EnrollmentDecisionService":
        """Create a decision service for the specified policy backend."""

        if backend == PolicyBackend.PYTHON:
            return cls(policy_adapter=PythonPolicyAdapter())
        if backend == PolicyBackend.JSONLOGIC:
            return cls(policy_adapter=JsonLogicPolicyAdapter())
        if backend == PolicyBackend.OPA:
            return cls(policy_adapter=OpaPolicyAdapter())

        raise ValueError(f"Unsupported policy backend '{backend.value}'.")

    def decide(self, session: Session, payload: StudentIntakePayload) -> EnrollmentDecision:
        """Return deterministic decision output for the given structured intake payload."""

        normalized_payload, normalization_warnings = self._normalize_payload(payload)
        policy_result = self.policy_adapter.evaluate(session, normalized_payload)

        return EnrollmentDecision(
            normalized_payload=normalized_payload,
            normalized_grade=normalized_payload.grade,
            normalized_stream_code=normalized_payload.stream_code,
            derived_subject_ids=policy_result.derived_subject_ids,
            defaults_applied=policy_result.defaults_applied,
            missing_fields=policy_result.missing_fields,
            clarification_items=policy_result.clarification_items,
            warnings=[*normalization_warnings, *policy_result.warnings],
            commit_allowed=policy_result.commit_allowed,
            applied_rule_codes=policy_result.applied_rule_codes,
        )

    def _normalize_payload(
        self,
        payload: StudentIntakePayload,
    ) -> tuple[NormalizedIntakePayload, list[str]]:
        """Normalize structured payload fields before policy evaluation."""

        warnings: list[str] = []

        normalized_name = _normalize_text(payload.student_name) or payload.student_name.strip()
        normalized_year_code_raw = (_normalize_text(payload.academic_year_code) or "").upper()
        normalized_year_code = self._normalize_academic_year_code(normalized_year_code_raw)
        if normalized_year_code != normalized_year_code_raw:
            warnings.append(
                f"Normalized academic_year_code from '{normalized_year_code_raw}' to '{normalized_year_code}'."
            )

        normalized_stream = _normalize_text(payload.stream_code)
        normalized_stream_code = normalized_stream.upper() if normalized_stream else None
        if normalized_stream_code in _STREAM_SYNONYMS:
            mapped_stream_code = _STREAM_SYNONYMS[normalized_stream_code]
            warnings.append(
                f"Mapped stream_code '{normalized_stream_code}' to '{mapped_stream_code}'."
            )
            normalized_stream_code = mapped_stream_code

        normalized_instrument = None
        raw_writing = _normalize_text(payload.writing_instrument)
        if raw_writing is not None:
            candidate = raw_writing.lower()
            if candidate in _ALLOWED_WRITING_INSTRUMENTS:
                normalized_instrument = candidate
            else:
                warnings.append(
                    f"Unsupported writing_instrument '{raw_writing}' ignored during normalization."
                )

        normalized_electives: list[str] = []
        seen_electives: set[str] = set()
        for raw_choice in payload.elective_choices:
            choice = (_normalize_text(raw_choice) or "").upper()
            if not choice:
                continue
            if choice in seen_electives:
                warnings.append(
                    f"Duplicate elective choice '{choice}' ignored during normalization."
                )
                continue
            normalized_electives.append(choice)
            seen_electives.add(choice)

        normalized_payload = NormalizedIntakePayload(
            student_name=normalized_name,
            grade=payload.grade,
            academic_year_code=normalized_year_code,
            writing_instrument=normalized_instrument,
            stream_code=normalized_stream_code,
            elective_choices=normalized_electives,
        )
        return normalized_payload, warnings

    @staticmethod
    def _normalize_academic_year_code(raw_value: str) -> str:
        """Normalize common academic-year variants into YYYY-YYYY format."""

        match = _YEAR_CODE_PATTERN.match(raw_value)
        if not match:
            return raw_value

        start_year = int(match.group("start"))
        end_token = match.group("end")
        if len(end_token) == 2:
            start_century = start_year // 100
            end_year = (start_century * 100) + int(end_token)
        else:
            end_year = int(end_token)

        if end_year < start_year:
            return raw_value
        return f"{start_year:04d}-{end_year:04d}"
