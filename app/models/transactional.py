"""Transactional models for student enrollment records."""

from datetime import date
from uuid import UUID

from sqlalchemy import Index
from sqlmodel import Field, SQLModel

from app.models.common import (
    EnrollmentStatus,
    EnrollmentSubjectType,
    StudentStatus,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
    enum_column,
)


class Student(UUIDPrimaryKeyMixin, TimestampMixin, SQLModel, table=True):
    """Student master record."""

    __tablename__ = "students"

    external_student_code: str = Field(max_length=64)
    first_name: str = Field(max_length=96)
    last_name: str | None = Field(default=None, max_length=96)
    date_of_birth: date | None = Field(default=None)
    status: StudentStatus = Field(
        default=StudentStatus.ACTIVE,
        sa_column=enum_column(StudentStatus, "student_status"),
    )

    __table_args__ = (
        Index(
            "ix_students_external_student_code",
            "external_student_code",
            unique=True,
        ),
    )


class Enrollment(UUIDPrimaryKeyMixin, TimestampMixin, SQLModel, table=True):
    """Enrollment for a student in a given academic year."""

    __tablename__ = "enrollments"

    student_id: UUID = Field(foreign_key="students.id")
    academic_year_id: UUID = Field(foreign_key="academic_years.id")
    grade_code: int = Field(foreign_key="grade_levels.grade_code", ge=1, le=12)
    stream_id: UUID | None = Field(default=None, foreign_key="streams.id")
    status: EnrollmentStatus = Field(
        default=EnrollmentStatus.DRAFT,
        sa_column=enum_column(EnrollmentStatus, "enrollment_status"),
    )

    __table_args__ = (
        Index(
            "ix_enrollments_student_academic_year",
            "student_id",
            "academic_year_id",
            unique=True,
        ),
    )


class EnrollmentSubject(UUIDPrimaryKeyMixin, TimestampMixin, SQLModel, table=True):
    """Subjects selected/assigned for an enrollment."""

    __tablename__ = "enrollment_subjects"

    enrollment_id: UUID = Field(foreign_key="enrollments.id")
    subject_id: UUID = Field(foreign_key="subjects.id")
    selection_type: EnrollmentSubjectType = Field(
        default=EnrollmentSubjectType.CORE,
        sa_column=enum_column(EnrollmentSubjectType, "enrollment_subject_type"),
    )
    assigned_by_policy: bool = Field(default=False)

    __table_args__ = (
        Index(
            "ix_enrollment_subjects_enrollment_subject",
            "enrollment_id",
            "subject_id",
            unique=True,
        ),
    )
