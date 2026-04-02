"""Phase 5 integration tests for rollback guarantees and audit persistence."""

from __future__ import annotations

import json
from types import MethodType

import pytest
from sqlmodel import select

from app.models.audit import ClarificationItem, IntakeSession
from app.models.common import ClarificationStatus, IntakeSessionStatus
from app.models.reference import Subject
from app.models.transactional import Enrollment, EnrollmentSubject, Student
from app.schemas.enrollment_decision import StudentIntakePayload
from app.schemas.intake_flow import IntakeClarifyRequest, IntakeCommitRequest
from app.services.errors import WorkflowCommitError
from app.services.intake_workflow_service import IntakeWorkflowService

pytestmark = pytest.mark.integration


def _audit_blob(intake_session: IntakeSession) -> dict[str, object]:
    """Deserialize normalized audit payload for assertions."""

    assert intake_session.normalized_input_text is not None
    return json.loads(intake_session.normalized_input_text)


def test_commit_rollback_prevents_partial_writes_on_failure(
    seeded_session,
    seeded_reference_data,
) -> None:
    """Commit errors must rollback student/enrollment writes atomically."""

    service = IntakeWorkflowService()
    analyze_response = service.analyze(
        seeded_session,
        StudentIntakePayload(
            student_name="Rollback Candidate",
            grade=11,
            academic_year_code=seeded_reference_data.active_academic_year_code,
            writing_instrument="pen",
            stream_code="PCM",
            elective_choices=["COMPUTER_SCIENCE"],
        ),
    )
    assert analyze_response.commit_allowed is True

    original_commit_entities = service._commit_enrollment_entities

    def _raise_after_upsert(self, session, payload, derived_subject_ids):
        original_commit_entities(
            session=session,
            payload=payload,
            derived_subject_ids=derived_subject_ids,
        )
        raise RuntimeError("forced commit failure")

    service._commit_enrollment_entities = MethodType(  # type: ignore[method-assign]
        _raise_after_upsert,
        service,
    )

    with pytest.raises(WorkflowCommitError, match="Commit failed and was rolled back"):
        service.commit(
            seeded_session,
            IntakeCommitRequest(session_id=analyze_response.session_id),
        )

    assert seeded_session.exec(select(Student)).all() == []
    assert seeded_session.exec(select(Enrollment)).all() == []
    assert seeded_session.exec(select(EnrollmentSubject)).all() == []

    intake_session = seeded_session.get(IntakeSession, analyze_response.session_id)
    assert intake_session is not None
    assert intake_session.status == IntakeSessionStatus.OPEN
    assert intake_session.completed_at is None
    assert _audit_blob(intake_session)["meta"] == {"event": "analyze"}


def test_clarification_and_audit_payload_persist_across_lifecycle(
    seeded_session,
    seeded_reference_data,
) -> None:
    """Clarification transitions and session audit payloads should stay consistent."""

    service = IntakeWorkflowService()

    analyze_response = service.analyze(
        seeded_session,
        StudentIntakePayload(
            student_name="Chirayu",
            grade=10,
            academic_year_code=seeded_reference_data.active_academic_year_code,
            writing_instrument=None,
            stream_code=None,
            elective_choices=[],
        ),
    )
    assert analyze_response.commit_allowed is False
    assert "elective_choices" in analyze_response.missing_fields

    intake_session = seeded_session.get(IntakeSession, analyze_response.session_id)
    assert intake_session is not None
    assert intake_session.status == IntakeSessionStatus.NEEDS_CLARIFICATION
    analyze_audit = _audit_blob(intake_session)
    assert analyze_audit["meta"] == {"event": "analyze"}

    clarification_items = seeded_session.exec(
        select(ClarificationItem).where(
            ClarificationItem.intake_session_id == analyze_response.session_id
        )
    ).all()
    assert len(clarification_items) == 1
    assert clarification_items[0].field_key == "elective_choices"
    assert clarification_items[0].status == ClarificationStatus.PENDING

    clarify_response = service.clarify(
        seeded_session,
        IntakeClarifyRequest(
            session_id=analyze_response.session_id,
            answers={"elective_choices": "FRENCH"},
        ),
    )
    assert clarify_response.commit_allowed is True
    assert clarify_response.clarification_items == []

    intake_session = seeded_session.get(IntakeSession, analyze_response.session_id)
    assert intake_session is not None
    assert intake_session.status == IntakeSessionStatus.OPEN
    clarify_audit = _audit_blob(intake_session)
    assert clarify_audit["meta"]["event"] == "clarify"
    assert clarify_audit["meta"]["answers"] == {"elective_choices": "FRENCH"}

    updated_items = seeded_session.exec(
        select(ClarificationItem).where(
            ClarificationItem.intake_session_id == analyze_response.session_id
        )
    ).all()
    assert len(updated_items) == 1
    assert updated_items[0].status == ClarificationStatus.ANSWERED
    assert updated_items[0].answered_value == "FRENCH"

    commit_response = service.commit(
        seeded_session,
        IntakeCommitRequest(session_id=analyze_response.session_id),
    )
    assert commit_response.committed is True
    assert commit_response.student_id is not None
    assert commit_response.enrollment_id is not None

    intake_session = seeded_session.get(IntakeSession, analyze_response.session_id)
    assert intake_session is not None
    assert intake_session.status == IntakeSessionStatus.COMPLETED
    assert intake_session.completed_at is not None

    commit_audit = _audit_blob(intake_session)
    assert commit_audit["meta"]["event"] == "commit"
    assert commit_audit["meta"]["committed"] is True
    assert commit_audit["meta"]["student_id"] == str(commit_response.student_id)
    assert commit_audit["meta"]["enrollment_id"] == str(commit_response.enrollment_id)

    pending_items = seeded_session.exec(
        select(ClarificationItem).where(
            ClarificationItem.intake_session_id == analyze_response.session_id,
            ClarificationItem.status == ClarificationStatus.PENDING,
        )
    ).all()
    assert pending_items == []

    french_subject = seeded_session.exec(
        select(Subject).where(Subject.subject_code == "FRENCH")
    ).one()
    enrollment_subjects = seeded_session.exec(
        select(EnrollmentSubject).where(
            EnrollmentSubject.enrollment_id == commit_response.enrollment_id
        )
    ).all()
    assert len(enrollment_subjects) == 1
    assert enrollment_subjects[0].subject_id == french_subject.id
