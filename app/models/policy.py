"""Policy-oriented models for deterministic rule storage."""

from uuid import UUID

from sqlalchemy import UniqueConstraint
from sqlmodel import Field, SQLModel

from app.models.common import (
    RuleTargetType,
    RuleType,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
    WritingInstrument,
    enum_column,
)


class GradePolicy(UUIDPrimaryKeyMixin, TimestampMixin, SQLModel, table=True):
    """Deterministic grade policy settings."""

    __tablename__ = "grade_policies"

    grade_code: int = Field(foreign_key="grade_levels.grade_code", ge=1, le=12)
    pen_required: bool = Field(default=False)
    stream_required: bool = Field(default=False)
    language_elective_required: bool = Field(default=False)
    language_elective_group_id: UUID | None = Field(default=None, foreign_key="elective_groups.id")
    default_writing_instrument: WritingInstrument | None = Field(
        default=None,
        sa_column=enum_column(WritingInstrument, "writing_instrument", nullable=True),
    )

    __table_args__ = (UniqueConstraint("grade_code", name="uq_grade_policies_grade_code"),)


class RuleDefinition(UUIDPrimaryKeyMixin, TimestampMixin, SQLModel, table=True):
    """Placeholder deterministic rules to be evaluated in future phases."""

    __tablename__ = "rule_definitions"

    rule_code: str = Field(max_length=64)
    rule_name: str = Field(max_length=128)
    description: str | None = Field(default=None, max_length=255)
    rule_type: RuleType = Field(sa_column=enum_column(RuleType, "rule_type"))
    evaluation_order: int = Field(default=100)
    is_active: bool = Field(default=True)

    __table_args__ = (UniqueConstraint("rule_code", name="uq_rule_definitions_rule_code"),)


class RuleTarget(UUIDPrimaryKeyMixin, TimestampMixin, SQLModel, table=True):
    """Target mapping for rule definitions."""

    __tablename__ = "rule_targets"

    rule_definition_id: UUID = Field(foreign_key="rule_definitions.id")
    target_type: RuleTargetType = Field(sa_column=enum_column(RuleTargetType, "rule_target_type"))
    target_key: str = Field(max_length=64)

    __table_args__ = (
        UniqueConstraint(
            "rule_definition_id",
            "target_type",
            "target_key",
            name="uq_rule_targets_rule_target",
        ),
    )
