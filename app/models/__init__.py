"""Model exports for convenient imports and metadata registration."""

from app.models.audit import ClarificationItem, IntakeSession
from app.models.policy import GradePolicy, RuleDefinition, RuleTarget
from app.models.reference import (
    AcademicYear,
    ElectiveGroup,
    ElectiveGroupSubject,
    GradeLevel,
    Stream,
    StreamSubjectTemplate,
    Subject,
)
from app.models.transactional import Enrollment, EnrollmentSubject, Student

__all__ = [
    "AcademicYear",
    "ClarificationItem",
    "ElectiveGroup",
    "ElectiveGroupSubject",
    "Enrollment",
    "EnrollmentSubject",
    "GradeLevel",
    "GradePolicy",
    "IntakeSession",
    "RuleDefinition",
    "RuleTarget",
    "Stream",
    "StreamSubjectTemplate",
    "Student",
    "Subject",
]
