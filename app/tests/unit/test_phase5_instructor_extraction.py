"""Phase 5 unit tests for Instructor extraction normalization behavior."""

import pytest

from app.llm.extractor import InstructorExtractionService
from app.schemas.nl_orchestration import StudentIntakeExtraction

pytestmark = pytest.mark.unit


def test_extraction_normalization_standardizes_fields() -> None:
    """Extraction normalization should trim text and normalize casing."""

    extraction = StudentIntakeExtraction(
        student_name="  Ravi Kumar  ",
        grade=10,
        academic_year_code=" 2026-2027 ",
        writing_instrument=" Pen ",
        stream_code=" pcm ",
        elective_choices=[" french ", "FRENCH", " Sanskrit "],
        confidence=0.95,
        is_ambiguous=False,
    )

    normalized = InstructorExtractionService._normalize_extraction(
        extraction,
        prompt="Ravi Kumar is in class 10.",
    )

    assert normalized.student_name == "Ravi Kumar"
    assert normalized.academic_year_code == "2026-2027"
    assert normalized.writing_instrument == "pen"
    assert normalized.stream_code == "PCM"
    assert normalized.elective_choices == ["FRENCH", "SANSKRIT"]
    assert normalized.confidence == pytest.approx(0.95)


def test_extraction_normalization_marks_unknown_prompt_patterns() -> None:
    """Unknown-style wording should reduce confidence and mark unknown fields."""

    extraction = StudentIntakeExtraction(
        student_name="Chirayu",
        grade=11,
        confidence=0.9,
        unknown_fields=[],
        is_ambiguous=False,
    )

    normalized = InstructorExtractionService._normalize_extraction(
        extraction,
        prompt="I don't know the stream yet.",
    )

    assert normalized.confidence == pytest.approx(0.6)
    assert normalized.unknown_fields == ["unknown"]


def test_extraction_normalization_caps_ambiguous_confidence() -> None:
    """Ambiguous extractions should cap confidence at 0.7 for safety."""

    extraction = StudentIntakeExtraction(
        student_name="Aarav",
        grade=None,
        confidence=0.92,
        is_ambiguous=True,
        ambiguity_reason="Class wording is unclear.",
    )

    normalized = InstructorExtractionService._normalize_extraction(
        extraction,
        prompt="Aarav is in senior class.",
    )

    assert normalized.confidence == pytest.approx(0.7)
