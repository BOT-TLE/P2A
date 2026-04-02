"""Audit/session models for intake and clarifications."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Column, DateTime, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from app.core.time import utc_now
from app.models.common import (
    ClarificationStatus,
    IntakeSessionStatus,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
    enum_column,
)


class IntakeSession(UUIDPrimaryKeyMixin, TimestampMixin, SQLModel, table=True):
    """Session records for user intake processing."""

    __tablename__ = "intake_sessions"

    session_key: str = Field(max_length=64, index=True)
    raw_input_text: str = Field(max_length=2000)
    normalized_input_text: str | None = Field(default=None, max_length=2000)
    status: IntakeSessionStatus = Field(
        default=IntakeSessionStatus.OPEN,
        sa_column=enum_column(IntakeSessionStatus, "intake_session_status"),
    )
    started_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True))
    completed_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))

    __table_args__ = (UniqueConstraint("session_key", name="uq_intake_sessions_session_key"),)


class ClarificationItem(UUIDPrimaryKeyMixin, TimestampMixin, SQLModel, table=True):
    """Clarification prompts required to complete an intake session."""

    __tablename__ = "clarification_items"

    intake_session_id: UUID = Field(foreign_key="intake_sessions.id")
    field_key: str = Field(max_length=96)
    question_text: str = Field(max_length=500)
    allowed_options: list[str] | None = Field(default=None, sa_column=Column(JSONB, nullable=True))
    default_value: Any | None = Field(default=None, sa_column=Column(JSONB, nullable=True))
    status: ClarificationStatus = Field(
        default=ClarificationStatus.PENDING,
        sa_column=enum_column(ClarificationStatus, "clarification_status"),
    )
    answered_value: Any | None = Field(default=None, sa_column=Column(JSONB, nullable=True))
    is_required: bool = Field(default=True)
