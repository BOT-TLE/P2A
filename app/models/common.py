"""Common model primitives shared across table modules."""

from datetime import datetime
from enum import StrEnum
from uuid import UUID, uuid4

from sqlalchemy import Column, DateTime, Enum as SQLEnum, func
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlmodel import Field, SQLModel

from app.core.time import utc_now


class SubjectCategory(StrEnum):
    """Subject category classification."""

    CORE = "CORE"
    ELECTIVE = "ELECTIVE"


class WritingInstrument(StrEnum):
    """Supported writing instrument defaults."""

    PENCIL = "PENCIL"
    PEN = "PEN"


class RuleType(StrEnum):
    """Rule category for deterministic policy execution."""

    POLICY_VALIDATION = "POLICY_VALIDATION"
    DERIVATION = "DERIVATION"
    CLARIFICATION = "CLARIFICATION"


class RuleTargetType(StrEnum):
    """Target type that a rule applies to."""

    GRADE_LEVEL = "GRADE_LEVEL"
    STREAM = "STREAM"
    ELECTIVE_GROUP = "ELECTIVE_GROUP"
    SUBJECT = "SUBJECT"


class StudentStatus(StrEnum):
    """Student lifecycle status."""

    ACTIVE = "ACTIVE"
    INACTIVE = "INACTIVE"


class EnrollmentStatus(StrEnum):
    """Enrollment lifecycle status."""

    DRAFT = "DRAFT"
    ACTIVE = "ACTIVE"
    WITHDRAWN = "WITHDRAWN"


class EnrollmentSubjectType(StrEnum):
    """How an enrollment subject was selected."""

    CORE = "CORE"
    ELECTIVE = "ELECTIVE"
    DERIVED = "DERIVED"


class IntakeSessionStatus(StrEnum):
    """Intake orchestration status."""

    OPEN = "OPEN"
    NEEDS_CLARIFICATION = "NEEDS_CLARIFICATION"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class ClarificationStatus(StrEnum):
    """Clarification lifecycle status."""

    PENDING = "PENDING"
    ANSWERED = "ANSWERED"
    SKIPPED = "SKIPPED"


class UUIDPrimaryKeyMixin(SQLModel):
    """Reusable UUID primary key definition."""

    id: UUID = Field(
        default_factory=uuid4,
        primary_key=True,
        nullable=False,
        sa_type=PGUUID(as_uuid=True),
    )


class TimestampMixin(SQLModel):
    """Reusable timestamp columns with server defaults."""

    created_at: datetime = Field(
        default_factory=utc_now,
        nullable=False,
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": func.now()},
    )
    updated_at: datetime = Field(
        default_factory=utc_now,
        nullable=False,
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": func.now(), "onupdate": func.now()},
    )


def enum_column(
    enum_type: type[StrEnum],
    enum_name: str,
    *,
    nullable: bool = False,
) -> Column:
    """Build a SQLAlchemy enum column using PostgreSQL enum types."""

    return Column(SQLEnum(enum_type, name=enum_name), nullable=nullable)
