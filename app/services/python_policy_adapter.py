"""Python-based deterministic policy adapter for enrollment decisions."""

from collections import OrderedDict
from uuid import UUID

from sqlmodel import Session, select

from app.models.common import RuleTargetType, WritingInstrument
from app.models.policy import GradePolicy, RuleDefinition, RuleTarget
from app.models.reference import (
    AcademicYear,
    ElectiveGroup,
    ElectiveGroupSubject,
    Stream,
    StreamSubjectTemplate,
    Subject,
)
from app.schemas.enrollment_decision import DecisionClarificationItem, NormalizedIntakePayload
from app.services.policy_adapter import PolicyAdapter, PolicyBackend, PolicyEvaluationResult


class PythonPolicyAdapter(PolicyAdapter):
    """Deterministic policy adapter powered by Python and SQLModel queries."""

    backend = PolicyBackend.PYTHON

    def evaluate(
        self,
        session: Session,
        normalized_payload: NormalizedIntakePayload,
    ) -> PolicyEvaluationResult:
        """Evaluate enrollment policy decisions for a normalized payload."""

        result = PolicyEvaluationResult()
        result.applied_rule_codes.extend(self._get_grade_rule_codes(session, normalized_payload.grade))

        self._validate_academic_year(session, normalized_payload, result)

        grade_policy = session.exec(
            select(GradePolicy).where(GradePolicy.grade_code == normalized_payload.grade)
        ).one_or_none()
        if grade_policy is None:
            self._add_missing_field(result, "grade")
            result.warnings.append(
                f"No grade policy configured for grade '{normalized_payload.grade}'."
            )
            result.commit_allowed = False
            return result

        subject_ids: list[UUID] = []
        seen_subject_ids: set[UUID] = set()

        self._apply_writing_instrument_policy(grade_policy, normalized_payload, result)
        self._apply_language_elective_policy(
            session,
            grade_policy,
            normalized_payload,
            subject_ids,
            seen_subject_ids,
            result,
        )
        self._apply_stream_policy(
            session,
            grade_policy,
            normalized_payload,
            subject_ids,
            seen_subject_ids,
            result,
        )

        result.derived_subject_ids = subject_ids
        result.commit_allowed = not result.missing_fields
        return result

    def _validate_academic_year(
        self,
        session: Session,
        payload: NormalizedIntakePayload,
        result: PolicyEvaluationResult,
    ) -> None:
        """Ensure the provided academic year code exists."""

        year = session.exec(
            select(AcademicYear).where(AcademicYear.code == payload.academic_year_code)
        ).one_or_none()
        if year is not None:
            return

        original_code = payload.academic_year_code
        available_codes = list(
            session.exec(
                select(AcademicYear.code).order_by(AcademicYear.start_date.desc())
            ).all()
        )
        active_codes = list(
            session.exec(
                select(AcademicYear.code)
                .where(AcademicYear.is_active.is_(True))
                .order_by(AcademicYear.start_date.desc())
            ).all()
        )
        if len(active_codes) == 1:
            payload.academic_year_code = active_codes[0]
            result.defaults_applied["academic_year_code"] = active_codes[0]
            result.warnings.append(
                "Unknown academic_year_code "
                f"'{original_code}' defaulted to active year '{active_codes[0]}'."
            )
            return

        self._add_missing_field(result, "academic_year_code")
        result.warnings.append(
            f"Unknown academic_year_code '{original_code}'."
        )
        result.clarification_items.append(
            DecisionClarificationItem(
                field_key="academic_year_code",
                question_text="Which academic year should be used for this enrollment?",
                allowed_options=available_codes,
                default_value=available_codes[0] if available_codes else None,
            )
        )

    def _apply_writing_instrument_policy(
        self,
        grade_policy: GradePolicy,
        payload: NormalizedIntakePayload,
        result: PolicyEvaluationResult,
    ) -> None:
        """Apply deterministic writing instrument default/requirement logic."""

        if not grade_policy.pen_required:
            return

        if payload.writing_instrument in {"pen", "pencil"}:
            return

        if grade_policy.default_writing_instrument is not None:
            normalized_default = grade_policy.default_writing_instrument.value.lower()
            payload.writing_instrument = normalized_default
            result.defaults_applied["writing_instrument"] = normalized_default
            return

        self._add_missing_field(result, "writing_instrument")
        result.clarification_items.append(
            DecisionClarificationItem(
                field_key="writing_instrument",
                question_text="Which writing instrument should be assigned?",
                allowed_options=[instrument.value.lower() for instrument in WritingInstrument],
                default_value=None,
            )
        )

    def _apply_language_elective_policy(
        self,
        session: Session,
        grade_policy: GradePolicy,
        payload: NormalizedIntakePayload,
        subject_ids: list[UUID],
        seen_subject_ids: set[UUID],
        result: PolicyEvaluationResult,
    ) -> None:
        """Enforce grade 9/10 language elective requirements."""

        if not grade_policy.language_elective_required:
            return

        if grade_policy.language_elective_group_id is None:
            self._add_missing_field(result, "elective_choices")
            result.warnings.append(
                f"Language elective policy for grade '{payload.grade}' has no elective group configured."
            )
            return

        group = session.get(ElectiveGroup, grade_policy.language_elective_group_id)
        if group is None:
            self._add_missing_field(result, "elective_choices")
            result.warnings.append(
                f"Language elective group '{grade_policy.language_elective_group_id}' not found."
            )
            return

        choices = session.exec(
            select(ElectiveGroupSubject, Subject)
            .join(Subject, Subject.id == ElectiveGroupSubject.subject_id)
            .where(ElectiveGroupSubject.elective_group_id == group.id)
            .order_by(ElectiveGroupSubject.sort_order)
        ).all()

        allowed_codes = [subject.subject_code for _, subject in choices]
        subject_id_by_code = {subject.subject_code: subject.id for _, subject in choices}
        default_choice: str | None = None

        if group.allow_default and group.default_subject_id is not None:
            default_subject = session.get(Subject, group.default_subject_id)
            default_choice = default_subject.subject_code if default_subject else None

        valid_choices = [code for code in payload.elective_choices if code in subject_id_by_code]
        invalid_choices = [code for code in payload.elective_choices if code not in subject_id_by_code]

        if invalid_choices:
            invalid_repr = ", ".join(invalid_choices)
            result.warnings.append(
                f"Ignoring invalid elective choices for grade {payload.grade}: {invalid_repr}."
            )

        if not valid_choices and default_choice is not None:
            payload.elective_choices = [default_choice]
            result.defaults_applied["elective_choices"] = [default_choice]
            valid_choices = [default_choice]

        if len(valid_choices) != 1:
            self._add_missing_field(result, "elective_choices")
            result.clarification_items.append(
                DecisionClarificationItem(
                    field_key="elective_choices",
                    question_text="Select exactly one language elective for this grade.",
                    allowed_options=allowed_codes,
                    default_value=default_choice,
                )
            )
            if len(valid_choices) > 1:
                result.warnings.append(
                    "Multiple language elective choices were provided; exactly one is required."
                )
            return

        selected_code = valid_choices[0]
        self._add_subject_once(
            subject_id_by_code[selected_code],
            selected_code,
            subject_ids,
            seen_subject_ids,
            result,
        )

    def _apply_stream_policy(
        self,
        session: Session,
        grade_policy: GradePolicy,
        payload: NormalizedIntakePayload,
        subject_ids: list[UUID],
        seen_subject_ids: set[UUID],
        result: PolicyEvaluationResult,
    ) -> None:
        """Enforce stream requirement and derive mandatory stream subjects."""

        if not grade_policy.stream_required:
            return

        active_streams = session.exec(
            select(Stream).where(Stream.is_active.is_(True)).order_by(Stream.stream_code)
        ).all()
        stream_by_code = {stream.stream_code: stream for stream in active_streams}
        allowed_stream_codes = list(stream_by_code.keys())

        if payload.stream_code is None:
            self._add_missing_field(result, "stream_code")
            result.clarification_items.append(
                DecisionClarificationItem(
                    field_key="stream_code",
                    question_text="Select a stream for grade 11/12 enrollment.",
                    allowed_options=allowed_stream_codes,
                    default_value=None,
                )
            )
            return

        stream = stream_by_code.get(payload.stream_code)
        if stream is None:
            self._add_missing_field(result, "stream_code")
            result.warnings.append(
                f"Unknown stream_code '{payload.stream_code}' for grade {payload.grade}."
            )
            narrowed_options = self._narrow_stream_options(
                requested_stream_code=payload.stream_code,
                allowed_stream_codes=allowed_stream_codes,
            )
            result.clarification_items.append(
                DecisionClarificationItem(
                    field_key="stream_code",
                    question_text="Select a valid stream for grade 11/12 enrollment.",
                    allowed_options=narrowed_options or allowed_stream_codes,
                    default_value=None,
                )
            )
            return

        templates = session.exec(
            select(StreamSubjectTemplate, Subject)
            .join(Subject, Subject.id == StreamSubjectTemplate.subject_id)
            .where(
                StreamSubjectTemplate.stream_id == stream.id,
                StreamSubjectTemplate.grade_code == payload.grade,
                StreamSubjectTemplate.is_mandatory.is_(True),
            )
            .order_by(Subject.subject_code)
        ).all()

        for template, subject in templates:
            self._add_subject_once(
                template.subject_id,
                subject.subject_code,
                subject_ids,
                seen_subject_ids,
                result,
            )

        optional_templates = session.exec(
            select(StreamSubjectTemplate, Subject)
            .join(Subject, Subject.id == StreamSubjectTemplate.subject_id)
            .where(
                StreamSubjectTemplate.stream_id == stream.id,
                StreamSubjectTemplate.grade_code == payload.grade,
                StreamSubjectTemplate.is_mandatory.is_(False),
            )
            .order_by(Subject.subject_code)
        ).all()
        if optional_templates:
            self._apply_stream_elective_policy(
                payload=payload,
                optional_templates=optional_templates,
                subject_ids=subject_ids,
                seen_subject_ids=seen_subject_ids,
                result=result,
            )

    def _apply_stream_elective_policy(
        self,
        *,
        payload: NormalizedIntakePayload,
        optional_templates: list[tuple[StreamSubjectTemplate, Subject]],
        subject_ids: list[UUID],
        seen_subject_ids: set[UUID],
        result: PolicyEvaluationResult,
    ) -> None:
        """Require one optional stream elective for grade 11/12 where configured."""

        subject_id_by_code = {subject.subject_code: template.subject_id for template, subject in optional_templates}
        allowed_codes = sorted(subject_id_by_code.keys())

        valid_choices = [code for code in payload.elective_choices if code in subject_id_by_code]
        invalid_choices = [code for code in payload.elective_choices if code not in subject_id_by_code]
        if invalid_choices:
            result.warnings.append(
                "Ignoring invalid stream elective choices: "
                + ", ".join(invalid_choices)
                + "."
            )

        if len(valid_choices) != 1:
            self._add_missing_field(result, "elective_choices")
            result.clarification_items.append(
                DecisionClarificationItem(
                    field_key="elective_choices",
                    question_text=(
                        f"Select exactly one elective for stream {payload.stream_code} in grade {payload.grade}."
                    ),
                    allowed_options=allowed_codes,
                    default_value=allowed_codes[0] if len(allowed_codes) == 1 else None,
                )
            )
            if len(valid_choices) > 1:
                result.warnings.append(
                    "Multiple stream elective choices were provided; exactly one is required."
                )
            return

        selected_code = valid_choices[0]
        self._add_subject_once(
            subject_id_by_code[selected_code],
            selected_code,
            subject_ids,
            seen_subject_ids,
            result,
        )

    @staticmethod
    def _narrow_stream_options(
        *,
        requested_stream_code: str,
        allowed_stream_codes: list[str],
    ) -> list[str]:
        """Return narrowed stream clarification options for generic stream names."""

        normalized = requested_stream_code.strip().upper()
        if normalized in {"SCIENCE", "SCI"}:
            narrowed = [code for code in allowed_stream_codes if code.startswith("PCM")]
            return narrowed
        if normalized in {"COMMERCE", "COM"}:
            narrowed = [code for code in allowed_stream_codes if code == "COMMERCE"]
            return narrowed
        if normalized in {"ARTS", "HUMANITIES", "HUMANITY"}:
            narrowed = [code for code in allowed_stream_codes if code == "HUMANITIES"]
            return narrowed
        return allowed_stream_codes

    @staticmethod
    def _add_subject_once(
        subject_id: UUID,
        subject_code: str,
        subject_ids: list[UUID],
        seen_subject_ids: set[UUID],
        result: PolicyEvaluationResult,
    ) -> None:
        """Add a subject once and emit a warning if a duplicate assignment is attempted."""

        if subject_id in seen_subject_ids:
            result.warnings.append(
                f"Duplicate subject assignment prevented for '{subject_code}'."
            )
            return

        subject_ids.append(subject_id)
        seen_subject_ids.add(subject_id)

    @staticmethod
    def _add_missing_field(result: PolicyEvaluationResult, field_key: str) -> None:
        """Add a missing field marker once."""

        if field_key not in result.missing_fields:
            result.missing_fields.append(field_key)

    @staticmethod
    def _get_grade_rule_codes(session: Session, grade: int) -> list[str]:
        """Return active rule codes targeted at the provided grade."""

        rows = session.exec(
            select(RuleDefinition.rule_code)
            .join(RuleTarget, RuleTarget.rule_definition_id == RuleDefinition.id)
            .where(
                RuleDefinition.is_active.is_(True),
                RuleTarget.target_type == RuleTargetType.GRADE_LEVEL,
                RuleTarget.target_key == str(grade),
            )
            .order_by(RuleDefinition.evaluation_order, RuleDefinition.rule_code)
        ).all()
        return list(OrderedDict.fromkeys(rows))
