"""Reference data models for academic structures and templates."""

from datetime import date
from uuid import UUID

from sqlalchemy import CheckConstraint, Column, Index, UniqueConstraint
from sqlmodel import Field, SQLModel

from app.models.common import SubjectCategory, TimestampMixin, UUIDPrimaryKeyMixin, enum_column


class AcademicYear(UUIDPrimaryKeyMixin, TimestampMixin, SQLModel, table=True):
    """Academic year master data."""

    __tablename__ = "academic_years"

    code: str = Field(max_length=16)
    name: str = Field(max_length=64)
    start_date: date
    end_date: date
    is_active: bool = Field(default=False)

    __table_args__ = (
        CheckConstraint("start_date <= end_date", name="ck_academic_years_date_range"),
        UniqueConstraint("code", name="uq_academic_years_code"),
    )


class GradeLevel(TimestampMixin, SQLModel, table=True):
    """Grade-level reference table for classes 1 through 12."""

    __tablename__ = "grade_levels"

    grade_code: int = Field(primary_key=True, ge=1, le=12)
    display_name: str = Field(max_length=32)
    sort_order: int = Field(default=0)

    __table_args__ = (
        CheckConstraint("grade_code BETWEEN 1 AND 12", name="ck_grade_levels_valid_range"),
        UniqueConstraint("display_name", name="uq_grade_levels_display_name"),
        UniqueConstraint("sort_order", name="uq_grade_levels_sort_order"),
    )


class Stream(UUIDPrimaryKeyMixin, TimestampMixin, SQLModel, table=True):
    """Stream reference table for senior-secondary configurations."""

    __tablename__ = "streams"

    stream_code: str = Field(max_length=32)
    stream_name: str = Field(max_length=64)
    description: str | None = Field(default=None, max_length=255)
    is_active: bool = Field(default=True)

    __table_args__ = (
        UniqueConstraint("stream_code", name="uq_streams_stream_code"),
        UniqueConstraint("stream_name", name="uq_streams_stream_name"),
    )


class Subject(UUIDPrimaryKeyMixin, TimestampMixin, SQLModel, table=True):
    """Subject catalog used by enrollment and policy records."""

    __tablename__ = "subjects"

    subject_code: str = Field(max_length=32)
    subject_name: str = Field(max_length=96)
    category: SubjectCategory = Field(sa_column=enum_column(SubjectCategory, "subject_category"))
    is_language: bool = Field(default=False)
    is_active: bool = Field(default=True)

    __table_args__ = (
        UniqueConstraint("subject_code", name="uq_subjects_subject_code"),
        UniqueConstraint("subject_name", name="uq_subjects_subject_name"),
    )


class ElectiveGroup(UUIDPrimaryKeyMixin, TimestampMixin, SQLModel, table=True):
    """Elective group definition for grade-level option sets."""

    __tablename__ = "elective_groups"

    group_code: str = Field(max_length=48)
    group_name: str = Field(max_length=96)
    grade_min: int = Field(ge=1, le=12)
    grade_max: int = Field(ge=1, le=12)
    is_required: bool = Field(default=True)
    allow_default: bool = Field(default=False)
    default_subject_id: UUID | None = Field(default=None, foreign_key="subjects.id")
    description: str | None = Field(default=None, max_length=255)

    __table_args__ = (
        CheckConstraint("grade_min BETWEEN 1 AND 12", name="ck_elective_groups_grade_min_range"),
        CheckConstraint("grade_max BETWEEN 1 AND 12", name="ck_elective_groups_grade_max_range"),
        CheckConstraint("grade_min <= grade_max", name="ck_elective_groups_grade_order"),
        UniqueConstraint("group_code", name="uq_elective_groups_group_code"),
    )


class ElectiveGroupSubject(UUIDPrimaryKeyMixin, TimestampMixin, SQLModel, table=True):
    """Subject mapping table for each elective group."""

    __tablename__ = "elective_group_subjects"

    elective_group_id: UUID = Field(foreign_key="elective_groups.id")
    subject_id: UUID = Field(foreign_key="subjects.id")
    sort_order: int = Field(default=1)

    __table_args__ = (
        UniqueConstraint(
            "elective_group_id",
            "subject_id",
            name="uq_elective_group_subjects_group_subject",
        ),
    )


class StreamSubjectTemplate(UUIDPrimaryKeyMixin, TimestampMixin, SQLModel, table=True):
    """Template subjects assigned by stream and grade."""

    __tablename__ = "stream_subject_templates"

    stream_id: UUID = Field(foreign_key="streams.id")
    subject_id: UUID = Field(foreign_key="subjects.id")
    grade_code: int = Field(foreign_key="grade_levels.grade_code", ge=1, le=12)
    is_mandatory: bool = Field(default=True)

    __table_args__ = (
        UniqueConstraint(
            "stream_id",
            "subject_id",
            "grade_code",
            name="uq_stream_subject_templates_stream_subject_grade",
        ),
        Index("ix_stream_subject_templates_stream_grade", "stream_id", "grade_code"),
    )
