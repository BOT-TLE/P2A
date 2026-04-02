"""Deterministic decision-service tests for Phase 2."""

import pytest
from sqlmodel import select

from app.models.reference import Stream, StreamSubjectTemplate, Subject
from app.schemas.enrollment_decision import StudentIntakePayload
from app.services.enrollment_decision_service import EnrollmentDecisionService
from app.services.policy_adapter import PolicyBackend

pytestmark = pytest.mark.integration


def test_ravi_grade_6_defaults_pen_and_allows_commit(seeded_session) -> None:
    """Grade 6 intake defaults writing instrument to pen and remains committable."""

    service = EnrollmentDecisionService()
    decision = service.decide(
        seeded_session,
        StudentIntakePayload(
            student_name="Ravi",
            grade=6,
            academic_year_code="2026-2027",
            writing_instrument=None,
            stream_code=None,
            elective_choices=[],
        ),
    )

    assert decision.normalized_grade == 6
    assert decision.defaults_applied.get("writing_instrument") == "pen"
    assert decision.commit_allowed is True
    assert "writing_instrument" not in decision.missing_fields
    assert not decision.clarification_items


def test_chirayu_grade_10_requires_language_elective(seeded_session) -> None:
    """Grade 10 intake without elective choice should request clarification."""

    service = EnrollmentDecisionService()
    decision = service.decide(
        seeded_session,
        StudentIntakePayload(
            student_name="Chirayu",
            grade=10,
            academic_year_code="2026-2027",
            writing_instrument=None,
            stream_code=None,
            elective_choices=[],
        ),
    )

    assert decision.commit_allowed is False
    assert "elective_choices" in decision.missing_fields

    clarification = next(
        item for item in decision.clarification_items if item.field_key == "elective_choices"
    )
    assert set(clarification.allowed_options) == {"FRENCH", "SANSKRIT"}
    assert clarification.default_value is None


def test_grade_11_without_stream_is_blocked_with_clarification(seeded_session) -> None:
    """Grade 11 intake requires stream selection before commit can be allowed."""

    service = EnrollmentDecisionService()
    decision = service.decide(
        seeded_session,
        StudentIntakePayload(
            student_name="Aarav",
            grade=11,
            academic_year_code="2026-2027",
            writing_instrument="pen",
            stream_code=None,
            elective_choices=[],
        ),
    )

    assert decision.commit_allowed is False
    assert "stream_code" in decision.missing_fields

    clarification = next(
        item for item in decision.clarification_items if item.field_key == "stream_code"
    )
    assert set(clarification.allowed_options) == {"PCM", "PCMB", "COMMERCE", "HUMANITIES"}


def test_grade_11_pcm_derives_required_stream_subjects(seeded_session) -> None:
    """Valid grade 11 PCM intake derives mandatory plus one configured stream elective."""

    service = EnrollmentDecisionService()
    decision = service.decide(
        seeded_session,
        StudentIntakePayload(
            student_name="Ishaan",
            grade=11,
            academic_year_code="2026-2027",
            writing_instrument="pen",
            stream_code="pcm",
            elective_choices=["computer_science"],
        ),
    )

    stream = seeded_session.exec(select(Stream).where(Stream.stream_code == "PCM")).one()
    expected_mandatory_subject_ids = {
        template.subject_id
        for template in seeded_session.exec(
            select(StreamSubjectTemplate).where(
                StreamSubjectTemplate.stream_id == stream.id,
                StreamSubjectTemplate.grade_code == 11,
                StreamSubjectTemplate.is_mandatory.is_(True),
            )
        ).all()
    }
    computer_science = seeded_session.exec(
        select(Subject).where(Subject.subject_code == "COMPUTER_SCIENCE")
    ).one()
    expected_subject_ids = { *expected_mandatory_subject_ids, computer_science.id }

    assert decision.commit_allowed is True
    assert set(decision.derived_subject_ids) == expected_subject_ids
    assert "stream_code" not in decision.missing_fields
    assert "elective_choices" not in decision.missing_fields


def test_duplicate_subject_assignment_is_prevented(seeded_session) -> None:
    """Duplicate elective choices are normalized and not assigned twice."""

    service = EnrollmentDecisionService()
    decision = service.decide(
        seeded_session,
        StudentIntakePayload(
            student_name="Mira",
            grade=10,
            academic_year_code="2026-2027",
            writing_instrument=None,
            stream_code=None,
            elective_choices=["french", "FRENCH"],
        ),
    )

    french_subject = seeded_session.exec(
        select(Subject).where(Subject.subject_code == "FRENCH")
    ).one()

    assert decision.commit_allowed is True
    assert decision.derived_subject_ids == [french_subject.id]
    assert any("Duplicate elective choice" in warning for warning in decision.warnings)


def test_grade_12_science_stream_requests_specific_stream_clarification(seeded_session) -> None:
    """Generic science stream wording should trigger narrowed stream clarification options."""

    service = EnrollmentDecisionService()
    decision = service.decide(
        seeded_session,
        StudentIntakePayload(
            student_name="Chirayu",
            grade=12,
            academic_year_code="2026-2027",
            writing_instrument="pen",
            stream_code="science",
            elective_choices=[],
        ),
    )

    assert decision.commit_allowed is False
    assert "stream_code" in decision.missing_fields
    stream_item = next(item for item in decision.clarification_items if item.field_key == "stream_code")
    assert set(stream_item.allowed_options) == {"PCM", "PCMB"}


def test_grade_12_pcm_requires_one_stream_elective(seeded_session) -> None:
    """Grade 12 stream flow should request one configured optional elective when missing."""

    service = EnrollmentDecisionService()
    decision = service.decide(
        seeded_session,
        StudentIntakePayload(
            student_name="Chirayu",
            grade=12,
            academic_year_code="2026-2027",
            writing_instrument="pen",
            stream_code="PCM",
            elective_choices=[],
        ),
    )

    assert decision.commit_allowed is False
    assert "elective_choices" in decision.missing_fields
    elective_item = next(item for item in decision.clarification_items if item.field_key == "elective_choices")
    assert set(elective_item.allowed_options) == {"BIOLOGY", "COMPUTER_SCIENCE"}


@pytest.mark.parametrize("backend", [PolicyBackend.JSONLOGIC, PolicyBackend.OPA])
def test_non_python_policy_backends_run_in_compatibility_mode(
    seeded_session,
    backend: PolicyBackend,
) -> None:
    """JSONLogic/OPA backend selectors should execute safely via deterministic fallback."""

    service = EnrollmentDecisionService.from_backend(backend)
    decision = service.decide(
        seeded_session,
        StudentIntakePayload(
            student_name="Compat Student",
            grade=6,
            academic_year_code="2026-2027",
            writing_instrument=None,
            stream_code=None,
            elective_choices=[],
        ),
    )

    assert decision.commit_allowed is True
    assert any(backend.value in warning for warning in decision.warnings)
