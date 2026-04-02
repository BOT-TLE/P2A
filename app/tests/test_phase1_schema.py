"""Integration tests for Phase 1 schema, migration, and seed data."""

from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlmodel import select

from app.models.policy import GradePolicy
from app.models.reference import AcademicYear, ElectiveGroup, ElectiveGroupSubject, GradeLevel, Subject
from app.models.transactional import Enrollment, EnrollmentSubject, Student

pytestmark = pytest.mark.integration


REQUIRED_TABLES = {
    "academic_years",
    "grade_levels",
    "streams",
    "subjects",
    "elective_groups",
    "elective_group_subjects",
    "stream_subject_templates",
    "grade_policies",
    "rule_definitions",
    "rule_targets",
    "students",
    "enrollments",
    "enrollment_subjects",
    "intake_sessions",
    "clarification_items",
}


def test_migrations_create_required_tables(test_engine) -> None:
    """Ensure Alembic migration created all required tables."""

    with test_engine.connect() as connection:
        rows = connection.execute(
            text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        ).scalars()
        actual_tables = set(rows)

    missing = REQUIRED_TABLES - actual_tables
    assert not missing, f"Missing expected tables: {sorted(missing)}"


def test_seed_data_loads_expected_reference_and_policy_data(seeded_session) -> None:
    """Verify required seed payloads are available after seed execution."""

    grade_count = len(seeded_session.exec(select(GradeLevel)).all())
    assert grade_count == 12

    language_group = seeded_session.exec(
        select(ElectiveGroup).where(ElectiveGroup.group_code == "LANGUAGE_9_10")
    ).one()

    language_subject_codes = {
        seeded_session.get(Subject, mapping.subject_id).subject_code
        for mapping in seeded_session.exec(
            select(ElectiveGroupSubject).where(
                ElectiveGroupSubject.elective_group_id == language_group.id
            )
        ).all()
    }
    assert language_subject_codes == {"FRENCH", "SANSKRIT"}

    grade_5_policy = seeded_session.exec(
        select(GradePolicy).where(GradePolicy.grade_code == 5)
    ).one()
    grade_10_policy = seeded_session.exec(
        select(GradePolicy).where(GradePolicy.grade_code == 10)
    ).one()
    grade_12_policy = seeded_session.exec(
        select(GradePolicy).where(GradePolicy.grade_code == 12)
    ).one()

    assert grade_5_policy.pen_required is False
    assert grade_10_policy.pen_required is True
    assert grade_10_policy.language_elective_required is True
    assert grade_12_policy.stream_required is True


def test_fk_integrity_blocks_invalid_enrollment_subject(seeded_session) -> None:
    """Ensure foreign key constraints reject missing subject references."""

    student = Student(external_student_code="S1001", first_name="Ravi")
    seeded_session.add(student)
    seeded_session.commit()
    seeded_session.refresh(student)

    year = seeded_session.exec(select(AcademicYear).where(AcademicYear.is_active.is_(True))).first()
    assert year is not None

    enrollment = Enrollment(
        student_id=student.id,
        academic_year_id=year.id,
        grade_code=6,
    )
    seeded_session.add(enrollment)
    seeded_session.commit()
    seeded_session.refresh(enrollment)

    invalid_subject_assignment = EnrollmentSubject(
        enrollment_id=enrollment.id,
        subject_id=uuid4(),
    )
    seeded_session.add(invalid_subject_assignment)

    with pytest.raises(IntegrityError):
        seeded_session.commit()

    seeded_session.rollback()


def test_uniqueness_constraints_are_enforced(seeded_session) -> None:
    """Ensure required uniqueness constraints are active."""

    student_a = Student(external_student_code="S2001", first_name="Chirayu")
    student_b = Student(external_student_code="S2001", first_name="Duplicate")
    seeded_session.add(student_a)
    seeded_session.add(student_b)

    with pytest.raises(IntegrityError):
        seeded_session.commit()

    seeded_session.rollback()

    primary_student = Student(external_student_code="S2002", first_name="Primary")
    seeded_session.add(primary_student)
    seeded_session.commit()
    seeded_session.refresh(primary_student)

    year = seeded_session.exec(select(AcademicYear).where(AcademicYear.is_active.is_(True))).one()

    enrollment_one = Enrollment(
        student_id=primary_student.id,
        academic_year_id=year.id,
        grade_code=9,
    )
    enrollment_two = Enrollment(
        student_id=primary_student.id,
        academic_year_id=year.id,
        grade_code=10,
    )
    seeded_session.add(enrollment_one)
    seeded_session.add(enrollment_two)

    with pytest.raises(IntegrityError):
        seeded_session.commit()

    seeded_session.rollback()

    seeded_session.add(enrollment_one)
    seeded_session.commit()
    seeded_session.refresh(enrollment_one)

    english = seeded_session.exec(select(Subject).where(Subject.subject_code == "ENGLISH")).one()

    seeded_session.add(
        EnrollmentSubject(
            enrollment_id=enrollment_one.id,
            subject_id=english.id,
        )
    )
    seeded_session.commit()

    seeded_session.add(
        EnrollmentSubject(
            enrollment_id=enrollment_one.id,
            subject_id=english.id,
        )
    )

    with pytest.raises(IntegrityError):
        seeded_session.commit()

    seeded_session.rollback()
