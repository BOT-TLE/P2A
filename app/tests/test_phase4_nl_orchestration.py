"""Phase 4 tests for natural-language orchestration with Instructor + PydanticAI."""

from dataclasses import dataclass

import pytest
from pydantic_ai.models.test import TestModel

from app.core.config import Settings
from app.llm.orchestrator import NaturalLanguageOrchestrator
from app.schemas.nl_orchestration import NaturalLanguageIntakeRequest, StudentIntakeExtraction


@dataclass
class _FakeExtractionService:
    """Test extraction service returning deterministic extraction payloads."""

    extraction: StudentIntakeExtraction

    def extract(self, prompt: str) -> StudentIntakeExtraction:
        return self.extraction


@pytest.mark.e2e
def test_nl_ravi_class_6_extracts_and_defaults_pen(seeded_session) -> None:
    """"Ravi is in class 6" should produce grade-6 analysis with pen default."""

    orchestrator = NaturalLanguageOrchestrator(
        extraction_service=_FakeExtractionService(
            StudentIntakeExtraction(
                student_name="Ravi",
                grade=6,
                confidence=0.95,
                is_ambiguous=False,
            )
        ),
        model=TestModel(call_tools="all"),
    )

    response = orchestrator.orchestrate(
        seeded_session,
        NaturalLanguageIntakeRequest(prompt="Ravi is in class 6", auto_commit=False),
    )

    assert response.commit_allowed is True
    assert response.normalized_payload is not None
    assert response.normalized_payload.grade == 6
    assert response.defaults_applied.get("writing_instrument") == "pen"


@pytest.mark.e2e
def test_nl_chirayu_class_10_extracts_and_requests_elective(seeded_session) -> None:
    """"Chirayu is in class 10" should return language-elective clarification."""

    orchestrator = NaturalLanguageOrchestrator(
        extraction_service=_FakeExtractionService(
            StudentIntakeExtraction(
                student_name="Chirayu",
                grade=10,
                confidence=0.95,
                is_ambiguous=False,
            )
        ),
        model=TestModel(call_tools="all"),
    )

    response = orchestrator.orchestrate(
        seeded_session,
        NaturalLanguageIntakeRequest(prompt="Chirayu is in class 10", auto_commit=False),
    )

    assert response.commit_allowed is False
    assert any(item.field_key == "elective_choices" for item in response.clarification_items)
    elective_item = next(item for item in response.clarification_items if item.field_key == "elective_choices")
    assert set(elective_item.allowed_options) == {"FRENCH", "SANSKRIT"}


@pytest.mark.e2e
def test_nl_ambiguous_grade_returns_clarification_without_guessing(seeded_session) -> None:
    """Ambiguous grade wording should request clarification instead of guessing."""

    orchestrator = NaturalLanguageOrchestrator(
        extraction_service=_FakeExtractionService(
            StudentIntakeExtraction(
                student_name="Ravi",
                grade=None,
                confidence=0.2,
                is_ambiguous=True,
                ambiguity_reason="The grade is unclear from the prompt.",
            )
        ),
        model=TestModel(call_tools="all"),
    )

    response = orchestrator.orchestrate(
        seeded_session,
        NaturalLanguageIntakeRequest(prompt="Ravi is in senior class", auto_commit=True),
    )

    assert response.session_id is None
    assert response.commit_allowed is False
    assert response.committed is False
    assert any(item.field_key == "grade" for item in response.clarification_items)


@pytest.mark.unit
def test_azure_config_validation_fails_clearly_for_missing_values() -> None:
    """Settings validation should fail fast when Azure env values are absent."""

    settings = Settings(
        azure_openai_api_key="",
        azure_openai_base_url="",
        azure_openai_model="",
    )
    with pytest.raises(
        ValueError,
        match="Missing required Azure OpenAI environment variables",
    ):
        settings.validate_azure_openai_config()
