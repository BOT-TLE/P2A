"""Intake workflow orchestration service for analyze, clarify, and commit APIs."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlmodel import Session, select

from app.models.audit import ClarificationItem, IntakeSession
from app.models.common import ClarificationStatus, EnrollmentStatus, EnrollmentSubjectType, IntakeSessionStatus, StudentStatus
from app.models.reference import AcademicYear, Stream, Subject
from app.models.transactional import Enrollment, EnrollmentSubject, Student
from app.schemas.enrollment_decision import DecisionClarificationItem, StudentIntakePayload
from app.schemas.intake_flow import (
    IntakeAnalyzeResponse,
    IntakeClarifyRequest,
    IntakeCommitRequest,
    IntakeCommitResponse,
    IntakePreviewResponse,
    IntakePreviewRequest,
    TableWritePlanItem,
    WritePlanFieldChange,
)
from app.services.enrollment_decision_service import EnrollmentDecisionService
from app.services.errors import (
    WorkflowCommitError,
    WorkflowPreviewError,
    WorkflowReferenceError,
    WorkflowServiceError,
    WorkflowSessionStateError,
    WorkflowValidationError,
)


_MAX_AUDIT_TEXT_LENGTH = 2000


class IntakeSessionNotFoundError(Exception):
    """Raised when an intake session cannot be found by id."""


@dataclass
class _CommitEntities:
    """Container for commit entity ids used in API response."""

    student_id: UUID
    enrollment_id: UUID
    subject_ids: list[UUID]


class IntakeWorkflowService:
    """Transactional orchestration around the deterministic decision engine."""

    def __init__(self, decision_service: EnrollmentDecisionService | None = None) -> None:
        """Initialize workflow service."""

        self.decision_service = decision_service or EnrollmentDecisionService()

    def analyze(self, session: Session, payload: StudentIntakePayload) -> IntakeAnalyzeResponse:
        """Analyze structured intake payload and persist intake session state."""

        try:
            decision = self.decision_service.decide(session, payload)
        except WorkflowServiceError:
            raise
        except Exception as exc:
            raise WorkflowValidationError(
                "Structured intake payload could not be analyzed by deterministic rules.",
                stage="analyze.decision",
                details={"error_type": type(exc).__name__},
            ) from exc

        intake_session = IntakeSession(
            session_key=uuid4().hex,
            raw_input_text=self._serialize_for_audit(payload.model_dump(mode="json")),
            normalized_input_text=self._build_decision_audit_blob(
                decision=decision,
                extra={"event": "analyze"},
            ),
            status=(
                IntakeSessionStatus.OPEN
                if decision.commit_allowed
                else IntakeSessionStatus.NEEDS_CLARIFICATION
            ),
        )
        session.add(intake_session)
        session.flush()

        self._insert_pending_clarification_items(
            session=session,
            intake_session_id=intake_session.id,
            items=decision.clarification_items,
        )

        try:
            session.commit()
        except Exception as exc:
            session.rollback()
            raise WorkflowCommitError(
                "Intake session could not be persisted during analyze.",
                stage="analyze.persist",
                details={"error_type": type(exc).__name__},
            ) from exc

        return IntakeAnalyzeResponse(
            session_id=intake_session.id,
            normalized_payload=decision.normalized_payload,
            clarification_items=decision.clarification_items,
            commit_allowed=decision.commit_allowed,
            missing_fields=decision.missing_fields,
            warnings=decision.warnings,
            defaults_applied=decision.defaults_applied,
            applied_rule_codes=decision.applied_rule_codes,
        )

    def list_active_academic_year_codes(self, session: Session) -> list[str]:
        """Return active academic year codes ordered by latest start date first."""

        rows = session.exec(
            select(AcademicYear.code)
            .where(AcademicYear.is_active.is_(True))
            .order_by(AcademicYear.start_date.desc())
        ).all()
        return list(rows)

    def resolve_default_academic_year_code(self, session: Session) -> str | None:
        """Return deterministic default academic year code when exactly one active year exists."""

        active_codes = self.list_active_academic_year_codes(session)
        if len(active_codes) == 1:
            return active_codes[0]
        return None

    def clarify(self, session: Session, request: IntakeClarifyRequest) -> IntakeAnalyzeResponse:
        """Apply clarification answers and rerun deterministic decision logic."""

        intake_session = self._get_intake_session(session, request.session_id)
        payload = self._load_payload_for_session(intake_session)

        self._apply_answers_to_payload(payload, request.answers)

        pending_items = session.exec(
            select(ClarificationItem).where(
                ClarificationItem.intake_session_id == intake_session.id,
                ClarificationItem.status == ClarificationStatus.PENDING,
            )
        ).all()
        pending_by_field: dict[str, list[ClarificationItem]] = {}
        for item in pending_items:
            pending_by_field.setdefault(item.field_key, []).append(item)

        for field_key, answer_value in request.answers.items():
            for item in pending_by_field.get(field_key, []):
                item.status = ClarificationStatus.ANSWERED
                item.answered_value = answer_value

        try:
            decision = self.decision_service.decide(session, payload)
        except WorkflowServiceError:
            raise
        except Exception as exc:
            raise WorkflowValidationError(
                "Clarification answers could not be validated against deterministic rules.",
                stage="clarify.decision",
                session_id=intake_session.id,
                details={"error_type": type(exc).__name__},
            ) from exc

        for item in pending_items:
            if item.status == ClarificationStatus.PENDING:
                item.status = ClarificationStatus.SKIPPED

        self._insert_pending_clarification_items(
            session=session,
            intake_session_id=intake_session.id,
            items=decision.clarification_items,
        )

        intake_session.status = (
            IntakeSessionStatus.OPEN
            if decision.commit_allowed
            else IntakeSessionStatus.NEEDS_CLARIFICATION
        )
        intake_session.normalized_input_text = self._build_decision_audit_blob(
            decision=decision,
            extra={"event": "clarify", "answers": request.answers},
        )

        try:
            session.commit()
        except Exception as exc:
            session.rollback()
            raise WorkflowCommitError(
                "Clarification updates could not be persisted for this intake session.",
                stage="clarify.persist",
                session_id=intake_session.id,
                details={"error_type": type(exc).__name__},
            ) from exc

        return IntakeAnalyzeResponse(
            session_id=intake_session.id,
            normalized_payload=decision.normalized_payload,
            clarification_items=decision.clarification_items,
            commit_allowed=decision.commit_allowed,
            missing_fields=decision.missing_fields,
            warnings=decision.warnings,
            defaults_applied=decision.defaults_applied,
            applied_rule_codes=decision.applied_rule_codes,
        )

    def preview(self, session: Session, request: IntakePreviewRequest) -> IntakePreviewResponse:
        """Return deterministic write preview without mutating business tables."""

        intake_session = self._get_intake_session(session, request.session_id)
        payload = self._load_payload_for_session(intake_session)
        try:
            decision = self.decision_service.decide(session, payload)
        except WorkflowServiceError:
            raise
        except Exception as exc:
            raise WorkflowPreviewError(
                "Preview could not be generated from the current session state.",
                stage="preview.decision",
                session_id=intake_session.id,
                details={"error_type": type(exc).__name__},
            ) from exc

        try:
            student_preview = self._build_student_write_plan(session, payload, decision.commit_allowed)
            enrollment_preview = self._build_enrollment_write_plan(
                session=session,
                payload=payload,
                decision_subject_ids=decision.derived_subject_ids,
                student_key=student_preview["student_key"],
                commit_allowed=decision.commit_allowed,
            )
            audit_plans = self._build_audit_write_plans(
                session=session,
                intake_session=intake_session,
                commit_allowed=decision.commit_allowed,
                next_clarifications=decision.clarification_items,
            )
        except WorkflowServiceError:
            raise
        except Exception as exc:
            raise WorkflowPreviewError(
                "Preview write-plan generation failed for the current session.",
                stage="preview.write_plan",
                session_id=intake_session.id,
                details={"error_type": type(exc).__name__},
            ) from exc
        answered_clarifications = self._get_answered_clarification_map(session, intake_session.id)

        table_plans = [
            student_preview["table_plan"],
            enrollment_preview["enrollment_table_plan"],
            enrollment_preview["subjects_table_plan"],
            *audit_plans,
        ]

        tables_touched = [
            plan.table_name
            for plan in table_plans
            if plan.operation not in {"no_change"}
        ]

        return IntakePreviewResponse(
            session_id=intake_session.id,
            commit_allowed=decision.commit_allowed,
            normalized_payload=decision.normalized_payload,
            defaults_applied=decision.defaults_applied,
            warnings=decision.warnings,
            missing_fields=decision.missing_fields,
            applied_rule_codes=decision.applied_rule_codes,
            derived_subject_ids=decision.derived_subject_ids,
            clarification_items=decision.clarification_items,
            clarification_answers_used=answered_clarifications,
            table_plans=table_plans,
            tables_touched=tables_touched,
        )

    def commit(self, session: Session, request: IntakeCommitRequest) -> IntakeCommitResponse:
        """Commit student/enrollment records when decision has no critical gaps."""

        intake_session = self._get_intake_session(session, request.session_id)
        payload = self._load_payload_for_session(intake_session)
        try:
            decision = self.decision_service.decide(session, payload)
        except WorkflowServiceError:
            raise
        except Exception as exc:
            raise WorkflowValidationError(
                "Commit pre-check failed because deterministic validation could not be completed.",
                stage="commit.precheck",
                session_id=intake_session.id,
                details={"error_type": type(exc).__name__},
            ) from exc

        try:
            self._refresh_pending_clarification_items(
                session=session,
                intake_session_id=intake_session.id,
                items=decision.clarification_items,
            )

            if not decision.commit_allowed:
                intake_session.status = IntakeSessionStatus.NEEDS_CLARIFICATION
                intake_session.normalized_input_text = self._build_decision_audit_blob(
                    decision=decision,
                    extra={"event": "commit", "committed": False},
                )
                session.commit()
                return IntakeCommitResponse(
                    session_id=intake_session.id,
                    commit_allowed=False,
                    committed=False,
                    clarification_items=decision.clarification_items,
                    warnings=decision.warnings,
                )

            commit_entities = self._commit_enrollment_entities(
                session=session,
                payload=payload,
                derived_subject_ids=decision.derived_subject_ids,
            )

            intake_session.status = IntakeSessionStatus.COMPLETED
            intake_session.completed_at = datetime.now(timezone.utc)
            intake_session.normalized_input_text = self._build_decision_audit_blob(
                decision=decision,
                extra={
                    "event": "commit",
                    "committed": True,
                    "student_id": str(commit_entities.student_id),
                    "enrollment_id": str(commit_entities.enrollment_id),
                    "subject_ids": [str(subject_id) for subject_id in commit_entities.subject_ids],
                },
            )

            session.commit()
        except WorkflowServiceError:
            session.rollback()
            raise
        except Exception as exc:
            session.rollback()
            raise WorkflowCommitError(
                "Commit failed and was rolled back. No partial business writes were kept.",
                stage="commit.transaction",
                session_id=intake_session.id,
                details={"error_type": type(exc).__name__},
            ) from exc

        return IntakeCommitResponse(
            session_id=intake_session.id,
            commit_allowed=True,
            committed=True,
            student_id=commit_entities.student_id,
            enrollment_id=commit_entities.enrollment_id,
            subject_ids=commit_entities.subject_ids,
            clarification_items=[],
            warnings=decision.warnings,
        )

    def _commit_enrollment_entities(
        self,
        session: Session,
        payload: StudentIntakePayload,
        derived_subject_ids: list[UUID],
    ) -> _CommitEntities:
        """Upsert student/enrollment and replace enrollment subjects deterministically."""

        student = self._upsert_student(session, payload.student_name)
        academic_year = session.exec(
            select(AcademicYear).where(AcademicYear.code == payload.academic_year_code)
        ).one_or_none()
        if academic_year is None:
            raise WorkflowReferenceError(
                f"Cannot commit: academic year '{payload.academic_year_code}' was not found.",
                stage="commit.reference_lookup",
                details={"academic_year_code": payload.academic_year_code},
            )

        stream_id: UUID | None = None
        if payload.stream_code:
            stream = session.exec(
                select(Stream).where(Stream.stream_code == payload.stream_code)
            ).one_or_none()
            if stream is None:
                raise WorkflowReferenceError(
                    f"Cannot commit: stream '{payload.stream_code}' was not found.",
                    stage="commit.reference_lookup",
                    details={"stream_code": payload.stream_code},
                )
            stream_id = stream.id

        enrollment = session.exec(
            select(Enrollment).where(
                Enrollment.student_id == student.id,
                Enrollment.academic_year_id == academic_year.id,
            )
        ).one_or_none()

        if enrollment is None:
            enrollment = Enrollment(
                student_id=student.id,
                academic_year_id=academic_year.id,
                grade_code=payload.grade,
                stream_id=stream_id,
                status=EnrollmentStatus.ACTIVE,
            )
            session.add(enrollment)
            session.flush()
        else:
            enrollment.grade_code = payload.grade
            enrollment.stream_id = stream_id
            enrollment.status = EnrollmentStatus.ACTIVE

        existing_subjects = session.exec(
            select(EnrollmentSubject).where(EnrollmentSubject.enrollment_id == enrollment.id)
        ).all()
        for subject in existing_subjects:
            session.delete(subject)

        ordered_unique_subject_ids: list[UUID] = []
        seen_subject_ids: set[UUID] = set()
        for subject_id in derived_subject_ids:
            if subject_id in seen_subject_ids:
                continue
            seen_subject_ids.add(subject_id)
            ordered_unique_subject_ids.append(subject_id)

        for subject_id in ordered_unique_subject_ids:
            subject_exists = session.get(Subject, subject_id)
            if subject_exists is None:
                raise WorkflowReferenceError(
                    "Cannot commit: one or more derived subjects are missing from reference data.",
                    stage="commit.reference_lookup",
                    details={"subject_id": str(subject_id)},
                )
            session.add(
                EnrollmentSubject(
                    enrollment_id=enrollment.id,
                    subject_id=subject_id,
                    selection_type=EnrollmentSubjectType.DERIVED,
                    assigned_by_policy=True,
                )
            )

        return _CommitEntities(
            student_id=student.id,
            enrollment_id=enrollment.id,
            subject_ids=ordered_unique_subject_ids,
        )

    def _upsert_student(self, session: Session, student_name: str) -> Student:
        """Upsert a student by deterministic external student code."""

        normalized_name = student_name.strip()
        external_code = self._build_external_student_code(normalized_name)

        student = session.exec(
            select(Student).where(Student.external_student_code == external_code)
        ).one_or_none()

        first_name, last_name = self._split_name(normalized_name)
        if student is None:
            student = Student(
                external_student_code=external_code,
                first_name=first_name,
                last_name=last_name,
                status=StudentStatus.ACTIVE,
            )
            session.add(student)
            session.flush()
            return student

        student.first_name = first_name
        student.last_name = last_name
        student.status = StudentStatus.ACTIVE
        return student

    def _get_intake_session(self, session: Session, session_id: UUID) -> IntakeSession:
        """Load intake session or raise domain error if missing."""

        intake_session = session.get(IntakeSession, session_id)
        if intake_session is None:
            raise IntakeSessionNotFoundError(f"Intake session '{session_id}' was not found.")
        return intake_session

    def _load_payload_for_session(self, intake_session: IntakeSession) -> StudentIntakePayload:
        """Reconstruct structured payload from persisted session state."""

        source_blob = intake_session.normalized_input_text or intake_session.raw_input_text
        try:
            source_data = json.loads(source_blob)
        except json.JSONDecodeError as exc:
            raise WorkflowSessionStateError(
                "Session payload is malformed and cannot be loaded.",
                stage="session.load_payload",
                session_id=intake_session.id,
                details={"error_type": type(exc).__name__},
            ) from exc

        payload_data = source_data.get("payload") if isinstance(source_data, dict) else None
        if isinstance(payload_data, dict):
            try:
                return StudentIntakePayload.model_validate(payload_data)
            except ValidationError as exc:
                raise WorkflowSessionStateError(
                    "Session payload is incomplete for deterministic re-evaluation.",
                    stage="session.load_payload",
                    session_id=intake_session.id,
                    details={"error_type": type(exc).__name__},
                ) from exc

        try:
            return StudentIntakePayload.model_validate(source_data)
        except ValidationError as exc:
            raise WorkflowSessionStateError(
                "Session raw payload is incomplete for deterministic re-evaluation.",
                stage="session.load_payload",
                session_id=intake_session.id,
                details={"error_type": type(exc).__name__},
            ) from exc

    def _insert_pending_clarification_items(
        self,
        session: Session,
        intake_session_id: UUID,
        items: list[DecisionClarificationItem],
    ) -> None:
        """Insert pending clarification items for current decision output."""

        for item in items:
            session.add(
                ClarificationItem(
                    intake_session_id=intake_session_id,
                    field_key=item.field_key,
                    question_text=item.question_text,
                    allowed_options=item.allowed_options,
                    default_value=item.default_value,
                    status=ClarificationStatus.PENDING,
                    is_required=True,
                )
            )

    def _refresh_pending_clarification_items(
        self,
        session: Session,
        intake_session_id: UUID,
        items: list[DecisionClarificationItem],
    ) -> None:
        """Mark existing pending items as skipped and insert current pending items."""

        existing_pending = session.exec(
            select(ClarificationItem).where(
                ClarificationItem.intake_session_id == intake_session_id,
                ClarificationItem.status == ClarificationStatus.PENDING,
            )
        ).all()
        for item in existing_pending:
            item.status = ClarificationStatus.SKIPPED

        self._insert_pending_clarification_items(
            session=session,
            intake_session_id=intake_session_id,
            items=items,
        )

    def _build_student_write_plan(
        self,
        session: Session,
        payload: StudentIntakePayload,
        commit_allowed: bool,
    ) -> dict[str, Any]:
        """Build deterministic preview of planned student upsert behavior."""

        normalized_name = payload.student_name.strip()
        external_code = self._build_external_student_code(normalized_name)
        first_name, last_name = self._split_name(normalized_name)

        existing_student = session.exec(
            select(Student).where(Student.external_student_code == external_code)
        ).one_or_none()

        notes: list[str] = []
        if not commit_allowed:
            notes.append(
                "Commit is currently blocked; this student plan is read-only preview."
            )

        if existing_student is None:
            return {
                "student_key": external_code,
                "table_plan": TableWritePlanItem(
                    table_name="students",
                    operation="insert",
                    key_identifier=f"external_student_code={external_code}",
                    field_changes=[
                        WritePlanFieldChange(field_name="first_name", before=None, after=first_name),
                        WritePlanFieldChange(field_name="last_name", before=None, after=last_name),
                        WritePlanFieldChange(
                            field_name="status",
                            before=None,
                            after=StudentStatus.ACTIVE.value,
                        ),
                    ],
                    notes=notes,
                ),
            }

        field_changes: list[WritePlanFieldChange] = []
        if existing_student.first_name != first_name:
            field_changes.append(
                WritePlanFieldChange(
                    field_name="first_name",
                    before=existing_student.first_name,
                    after=first_name,
                )
            )
        if existing_student.last_name != last_name:
            field_changes.append(
                WritePlanFieldChange(
                    field_name="last_name",
                    before=existing_student.last_name,
                    after=last_name,
                )
            )
        if existing_student.status != StudentStatus.ACTIVE:
            field_changes.append(
                WritePlanFieldChange(
                    field_name="status",
                    before=existing_student.status.value,
                    after=StudentStatus.ACTIVE.value,
                )
            )

        operation = "update" if field_changes else "no_change"
        if operation == "no_change":
            notes.append("Existing student row already matches deterministic upsert state.")

        return {
            "student_key": external_code,
            "table_plan": TableWritePlanItem(
                table_name="students",
                operation=operation,
                key_identifier=f"external_student_code={external_code}",
                field_changes=field_changes,
                notes=notes,
            ),
        }

    def _build_enrollment_write_plan(
        self,
        session: Session,
        payload: StudentIntakePayload,
        decision_subject_ids: list[UUID],
        student_key: str,
        commit_allowed: bool,
    ) -> dict[str, TableWritePlanItem]:
        """Build deterministic preview of enrollment and enrollment-subject writes."""

        notes: list[str] = []
        if not commit_allowed:
            notes.append(
                "Commit is currently blocked; this enrollment plan is read-only preview."
            )

        academic_year = session.exec(
            select(AcademicYear).where(AcademicYear.code == payload.academic_year_code)
        ).one_or_none()
        stream = (
            session.exec(select(Stream).where(Stream.stream_code == payload.stream_code)).one_or_none()
            if payload.stream_code
            else None
        )

        existing_student = session.exec(
            select(Student).where(Student.external_student_code == student_key)
        ).one_or_none()

        existing_enrollment: Enrollment | None = None
        if existing_student is not None and academic_year is not None:
            existing_enrollment = session.exec(
                select(Enrollment).where(
                    Enrollment.student_id == existing_student.id,
                    Enrollment.academic_year_id == academic_year.id,
                )
            ).one_or_none()

        enrollment_changes: list[WritePlanFieldChange] = []
        if existing_enrollment is None:
            operation = "insert"
            enrollment_changes.extend(
                [
                    WritePlanFieldChange(
                        field_name="grade_code",
                        before=None,
                        after=payload.grade,
                    ),
                    WritePlanFieldChange(
                        field_name="stream_code",
                        before=None,
                        after=payload.stream_code,
                    ),
                    WritePlanFieldChange(
                        field_name="status",
                        before=None,
                        after=EnrollmentStatus.ACTIVE.value,
                    ),
                ]
            )
        else:
            if existing_enrollment.grade_code != payload.grade:
                enrollment_changes.append(
                    WritePlanFieldChange(
                        field_name="grade_code",
                        before=existing_enrollment.grade_code,
                        after=payload.grade,
                    )
                )

            existing_stream = (
                session.get(Stream, existing_enrollment.stream_id)
                if existing_enrollment.stream_id
                else None
            )
            existing_stream_code = existing_stream.stream_code if existing_stream else None
            if existing_stream_code != payload.stream_code:
                enrollment_changes.append(
                    WritePlanFieldChange(
                        field_name="stream_code",
                        before=existing_stream_code,
                        after=payload.stream_code,
                    )
                )

            if existing_enrollment.status != EnrollmentStatus.ACTIVE:
                enrollment_changes.append(
                    WritePlanFieldChange(
                        field_name="status",
                        before=existing_enrollment.status.value,
                        after=EnrollmentStatus.ACTIVE.value,
                    )
                )

            operation = "update" if enrollment_changes else "no_change"
            if operation == "no_change":
                notes.append("Existing enrollment row already matches deterministic target state.")

        if academic_year is None:
            notes.append("Academic year not found for payload; enrollment write cannot be resolved.")
        if payload.stream_code and stream is None:
            notes.append(f"Stream '{payload.stream_code}' not found in reference data.")

        enrollment_key = f"student={student_key}, academic_year={payload.academic_year_code}"
        enrollment_plan = TableWritePlanItem(
            table_name="enrollments",
            operation=operation,
            key_identifier=enrollment_key,
            field_changes=enrollment_changes,
            notes=notes,
        )

        existing_subject_codes: list[str] = []
        if existing_enrollment is not None:
            existing_subject_codes = list(
                session.exec(
                    select(Subject.subject_code)
                    .join(
                        EnrollmentSubject,
                        EnrollmentSubject.subject_id == Subject.id,
                    )
                    .where(EnrollmentSubject.enrollment_id == existing_enrollment.id)
                    .order_by(Subject.subject_code)
                ).all()
            )

        target_subject_ids: list[UUID] = []
        seen_subject_ids: set[UUID] = set()
        for subject_id in decision_subject_ids:
            if subject_id in seen_subject_ids:
                continue
            seen_subject_ids.add(subject_id)
            target_subject_ids.append(subject_id)

        target_subject_codes = self._subject_codes_for_ids(session, target_subject_ids)
        subject_changes = [
            WritePlanFieldChange(
                field_name="subject_codes",
                before=existing_subject_codes,
                after=target_subject_codes,
            )
        ]

        if existing_enrollment is None:
            subjects_operation = "insert"
        elif existing_subject_codes == target_subject_codes:
            subjects_operation = "no_change"
        else:
            subjects_operation = "replace"

        subject_notes = []
        if not commit_allowed:
            subject_notes.append(
                "Commit is currently blocked; enrollment_subjects remain unchanged."
            )
        if subjects_operation == "no_change":
            subject_notes.append("Existing enrollment_subjects already match deterministic target subjects.")

        subjects_plan = TableWritePlanItem(
            table_name="enrollment_subjects",
            operation=subjects_operation,
            key_identifier=enrollment_key,
            field_changes=subject_changes,
            notes=subject_notes,
        )

        return {
            "enrollment_table_plan": enrollment_plan,
            "subjects_table_plan": subjects_plan,
        }

    def _build_audit_write_plans(
        self,
        session: Session,
        intake_session: IntakeSession,
        commit_allowed: bool,
        next_clarifications: list[DecisionClarificationItem],
    ) -> list[TableWritePlanItem]:
        """Build deterministic preview for intake session and clarification audit tables."""

        expected_status = (
            IntakeSessionStatus.COMPLETED.value
            if commit_allowed
            else IntakeSessionStatus.NEEDS_CLARIFICATION.value
        )

        session_notes = [
            "Preview generated using current session payload and deterministic rules.",
            "Commit re-evaluates deterministic rules from session state immediately before write.",
        ]
        if not commit_allowed:
            session_notes.append("Business-table writes will remain blocked until required clarifications are resolved.")

        intake_session_plan = TableWritePlanItem(
            table_name="intake_sessions",
            operation="update",
            key_identifier=str(intake_session.id),
            field_changes=[
                WritePlanFieldChange(
                    field_name="status",
                    before=intake_session.status.value,
                    after=expected_status,
                )
            ],
            notes=session_notes,
        )

        existing_pending_count = len(
            session.exec(
                select(ClarificationItem).where(
                    ClarificationItem.intake_session_id == intake_session.id,
                    ClarificationItem.status == ClarificationStatus.PENDING,
                )
            ).all()
        )
        next_pending_count = len(next_clarifications)

        if existing_pending_count == 0 and next_pending_count == 0:
            operation = "no_change"
        elif existing_pending_count > 0 and next_pending_count == 0:
            operation = "update"
        elif existing_pending_count == 0 and next_pending_count > 0:
            operation = "insert"
        else:
            operation = "update+insert"

        clarification_plan = TableWritePlanItem(
            table_name="clarification_items",
            operation=operation,
            key_identifier=str(intake_session.id),
            field_changes=[
                WritePlanFieldChange(
                    field_name="pending_item_count",
                    before=existing_pending_count,
                    after=next_pending_count,
                )
            ],
            notes=[
                "Commit refreshes pending clarification rows from deterministic decision output.",
            ],
        )

        return [intake_session_plan, clarification_plan]

    def _get_answered_clarification_map(
        self,
        session: Session,
        intake_session_id: UUID,
    ) -> dict[str, Any]:
        """Return latest answered clarification values by field key for preview display."""

        answered_rows = session.exec(
            select(ClarificationItem)
            .where(
                ClarificationItem.intake_session_id == intake_session_id,
                ClarificationItem.status == ClarificationStatus.ANSWERED,
            )
            .order_by(ClarificationItem.created_at.asc())
        ).all()

        answers: dict[str, Any] = {}
        for row in answered_rows:
            answers[row.field_key] = row.answered_value
        return answers

    @staticmethod
    def _subject_codes_for_ids(session: Session, subject_ids: list[UUID]) -> list[str]:
        """Resolve subject ids to stable sorted subject-code list."""

        if not subject_ids:
            return []

        rows = session.exec(
            select(Subject.subject_code).where(Subject.id.in_(subject_ids))
        ).all()
        return sorted(rows)

    def _apply_answers_to_payload(
        self,
        payload: StudentIntakePayload,
        answers: dict[str, Any],
    ) -> None:
        """Apply clarification answers to a structured intake payload."""

        for field_key, answer in answers.items():
            if field_key == "writing_instrument":
                payload.writing_instrument = str(answer) if answer is not None else None
                continue

            if field_key == "stream_code":
                payload.stream_code = str(answer) if answer is not None else None
                continue

            if field_key == "academic_year_code":
                academic_year = str(answer).strip()
                if not academic_year:
                    raise WorkflowValidationError(
                        "Academic year clarification cannot be blank.",
                        stage="clarify.answers",
                        details={"field_key": field_key},
                    )
                payload.academic_year_code = academic_year
                continue

            if field_key == "grade":
                try:
                    payload.grade = int(answer)
                except (TypeError, ValueError) as exc:
                    raise WorkflowValidationError(
                        "Grade clarification must be a number from 1 to 12.",
                        stage="clarify.answers",
                        details={"field_key": field_key, "value": answer},
                    ) from exc
                continue

            if field_key == "elective_choices":
                if answer is None:
                    payload.elective_choices = []
                elif isinstance(answer, list):
                    payload.elective_choices = [str(value) for value in answer]
                else:
                    raw_answer = str(answer).strip()
                    if "," in raw_answer:
                        payload.elective_choices = [
                            item.strip()
                            for item in raw_answer.split(",")
                            if item.strip()
                        ]
                    elif raw_answer:
                        payload.elective_choices = [raw_answer]
                    else:
                        payload.elective_choices = []
                continue

            if field_key == "student_name" and answer is not None:
                payload.student_name = str(answer)

    def _build_decision_audit_blob(self, *, decision: Any, extra: dict[str, Any]) -> str:
        """Build compact audit JSON for persisted session state."""

        payload = {
            "payload": decision.normalized_payload.model_dump(mode="json"),
            "decision": {
                "missing_fields": decision.missing_fields,
                "commit_allowed": decision.commit_allowed,
                "applied_rule_codes": decision.applied_rule_codes,
                "defaults_applied": decision.defaults_applied,
                "derived_subject_ids": [str(subject_id) for subject_id in decision.derived_subject_ids],
            },
            "meta": extra,
        }
        return self._serialize_for_audit(payload)

    @staticmethod
    def _serialize_for_audit(payload: Any) -> str:
        """Serialize payload to constrained text field size for audit traceability."""

        serialized = json.dumps(payload, separators=(",", ":"), sort_keys=True)
        if len(serialized) <= _MAX_AUDIT_TEXT_LENGTH:
            return serialized

        truncated_payload = {
            "truncated": True,
            "message": "Audit payload truncated to fit storage limit.",
        }
        fallback = json.dumps(truncated_payload, separators=(",", ":"), sort_keys=True)
        return fallback[:_MAX_AUDIT_TEXT_LENGTH]

    @staticmethod
    def _split_name(student_name: str) -> tuple[str, str | None]:
        """Split full name into first and last name components."""

        parts = [part for part in student_name.strip().split(" ") if part]
        if not parts:
            return "Student", None
        if len(parts) == 1:
            return parts[0], None
        return parts[0], " ".join(parts[1:])

    @staticmethod
    def _build_external_student_code(student_name: str) -> str:
        """Create deterministic external student code from normalized student name."""

        digest = hashlib.sha1(student_name.lower().encode("utf-8"), usedforsecurity=False).hexdigest()
        return f"AUTO-{digest[:12].upper()}"
