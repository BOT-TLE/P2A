"""End-to-end API tests for Phase 3 intake workflow."""

from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.models.audit import IntakeSession
from app.models.common import IntakeSessionStatus
from app.models.reference import AcademicYear, Subject
from app.models.transactional import Enrollment, EnrollmentSubject, Student

pytestmark = pytest.mark.e2e


def test_grade_10_flow_analyze_clarify_commit(api_client: TestClient, test_engine) -> None:
    """Grade 10 flow should require elective clarification before successful commit."""

    analyze_response = api_client.post(
        "/intake/analyze",
        json={
            "student_name": "Chirayu",
            "grade": 10,
            "academic_year_code": "2026-2027",
            "writing_instrument": None,
            "stream_code": None,
            "elective_choices": [],
        },
    )
    assert analyze_response.status_code == 200
    analyze_data = analyze_response.json()

    assert analyze_data["commit_allowed"] is False
    session_id = analyze_data["session_id"]
    assert any(
        item["field_key"] == "elective_choices"
        for item in analyze_data["clarification_items"]
    )

    clarify_response = api_client.post(
        "/intake/clarify",
        json={
            "session_id": session_id,
            "answers": {"elective_choices": "FRENCH"},
        },
    )
    assert clarify_response.status_code == 200
    clarify_data = clarify_response.json()

    assert clarify_data["commit_allowed"] is True
    assert clarify_data["clarification_items"] == []

    commit_response = api_client.post(
        "/intake/commit",
        json={"session_id": session_id},
    )
    assert commit_response.status_code == 200
    commit_data = commit_response.json()

    assert commit_data["committed"] is True
    assert commit_data["commit_allowed"] is True

    with Session(test_engine) as assertion_session:
        intake_session = assertion_session.get(IntakeSession, UUID(session_id))
        assert intake_session is not None
        assert intake_session.status == IntakeSessionStatus.COMPLETED

        student = assertion_session.exec(select(Student)).one()
        academic_year = assertion_session.exec(
            select(AcademicYear).where(AcademicYear.code == "2026-2027")
        ).one()
        enrollment = assertion_session.exec(
            select(Enrollment).where(
                Enrollment.student_id == student.id,
                Enrollment.academic_year_id == academic_year.id,
            )
        ).one()

        french = assertion_session.exec(
            select(Subject).where(Subject.subject_code == "FRENCH")
        ).one()
        enrollment_subjects = assertion_session.exec(
            select(EnrollmentSubject).where(EnrollmentSubject.enrollment_id == enrollment.id)
        ).all()

        assert len(enrollment_subjects) == 1
        assert enrollment_subjects[0].subject_id == french.id
        assert "enrollment_id" in (intake_session.normalized_input_text or "")


def test_commit_blocked_when_grade_11_stream_missing(api_client: TestClient, test_engine) -> None:
    """Commit endpoint must block grade 11 enrollment when stream is missing."""

    analyze_response = api_client.post(
        "/intake/analyze",
        json={
            "student_name": "Ravi",
            "grade": 11,
            "academic_year_code": "2026-2027",
            "writing_instrument": "pen",
            "stream_code": None,
            "elective_choices": [],
        },
    )
    assert analyze_response.status_code == 200
    analyze_data = analyze_response.json()

    assert analyze_data["commit_allowed"] is False
    session_id = analyze_data["session_id"]

    commit_response = api_client.post(
        "/intake/commit",
        json={"session_id": session_id},
    )
    assert commit_response.status_code == 200
    commit_data = commit_response.json()

    assert commit_data["committed"] is False
    assert commit_data["commit_allowed"] is False
    assert any(
        item["field_key"] == "stream_code"
        for item in commit_data["clarification_items"]
    )

    with Session(test_engine) as assertion_session:
        students = assertion_session.exec(select(Student)).all()
        enrollments = assertion_session.exec(select(Enrollment)).all()
        assert students == []
        assert enrollments == []


def test_successful_commit_creates_student_enrollment_subjects_and_audit(api_client: TestClient, test_engine) -> None:
    """Successful commit should create student, enrollment, subjects, and keep session audit linkage."""

    analyze_response = api_client.post(
        "/intake/analyze",
        json={
            "student_name": "Aarav",
            "grade": 11,
            "academic_year_code": "2026-2027",
            "writing_instrument": "pen",
            "stream_code": "PCM",
            "elective_choices": ["COMPUTER_SCIENCE"],
        },
    )
    assert analyze_response.status_code == 200
    analyze_data = analyze_response.json()

    assert analyze_data["commit_allowed"] is True
    session_id = analyze_data["session_id"]

    commit_response = api_client.post(
        "/intake/commit",
        json={"session_id": session_id},
    )
    assert commit_response.status_code == 200
    commit_data = commit_response.json()

    assert commit_data["committed"] is True
    assert commit_data["student_id"] is not None
    assert commit_data["enrollment_id"] is not None
    assert len(commit_data["subject_ids"]) > 0

    with Session(test_engine) as assertion_session:
        student = assertion_session.get(Student, UUID(commit_data["student_id"]))
        enrollment = assertion_session.get(Enrollment, UUID(commit_data["enrollment_id"]))
        assert student is not None
        assert enrollment is not None

        enrollment_subjects = assertion_session.exec(
            select(EnrollmentSubject).where(EnrollmentSubject.enrollment_id == enrollment.id)
        ).all()
        assert len(enrollment_subjects) == len(set(commit_data["subject_ids"]))

        intake_session = assertion_session.get(IntakeSession, UUID(session_id))
        assert intake_session is not None
        assert intake_session.status == IntakeSessionStatus.COMPLETED
        assert commit_data["student_id"] in (intake_session.normalized_input_text or "")
        assert commit_data["enrollment_id"] in (intake_session.normalized_input_text or "")
