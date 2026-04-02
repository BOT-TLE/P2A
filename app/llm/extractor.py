"""Instructor-based schema-first extraction from natural-language intake prompts."""

from __future__ import annotations

import re

import instructor
from instructor import Instructor

from app.llm.provider import AzureOpenAIProvider
from app.schemas.nl_orchestration import StudentIntakeExtraction
from app.services.errors import WorkflowValidationError


_UNKNOWN_PATTERN = re.compile(r"\b(i\s+don'?t\s+know|dont\s+know|unknown|not\s+sure)\b", re.IGNORECASE)


class InstructorExtractionService:
    """Extract structured student intake payloads from natural-language prompts."""

    def __init__(
        self,
        provider: AzureOpenAIProvider | None = None,
        instructor_client: Instructor | None = None,
    ) -> None:
        """Initialize extraction service with Azure provider or prebuilt Instructor client."""

        self.provider = provider or AzureOpenAIProvider()
        self._instructor_client = instructor_client

    def extract(self, prompt: str) -> StudentIntakeExtraction:
        """Run Instructor extraction and return a normalized extraction object."""

        try:
            extraction = self._get_client().chat.completions.create(
                model=self.provider.model_name,
                response_model=StudentIntakeExtraction,
                temperature=0,
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "Extract student intake details from the user prompt into the schema. "
                            "Do not invent missing values. Mark is_ambiguous true when uncertain. "
                            "Set confidence lower when wording is unclear. "
                            "If the user indicates they do not know a required value, include the field in unknown_fields."
                        ),
                    },
                    {"role": "user", "content": prompt},
                ],
            )
        except Exception as exc:
            raise WorkflowValidationError(
                "Natural-language extraction failed. Please refine the prompt and retry.",
                stage="nl.extract",
                details={"error_type": type(exc).__name__},
            ) from exc
        return self._normalize_extraction(extraction, prompt)

    def _get_client(self) -> Instructor:
        """Build or return a cached Instructor client."""

        if self._instructor_client is not None:
            return self._instructor_client

        openai_client = self.provider.build_openai_client()
        self._instructor_client = instructor.from_openai(
            openai_client,
            mode=instructor.Mode.TOOLS,
        )
        return self._instructor_client

    @staticmethod
    def _normalize_extraction(
        extraction: StudentIntakeExtraction,
        prompt: str,
    ) -> StudentIntakeExtraction:
        """Normalize extraction values for downstream deterministic services."""

        if extraction.student_name:
            extraction.student_name = extraction.student_name.strip()
        if extraction.academic_year_code:
            extraction.academic_year_code = extraction.academic_year_code.strip().upper()
        if extraction.writing_instrument:
            extraction.writing_instrument = extraction.writing_instrument.strip().lower()
        if extraction.stream_code:
            extraction.stream_code = extraction.stream_code.strip().upper()

        normalized_choices: list[str] = []
        for choice in extraction.elective_choices:
            normalized_choice = choice.strip().upper()
            if normalized_choice and normalized_choice not in normalized_choices:
                normalized_choices.append(normalized_choice)
        extraction.elective_choices = normalized_choices

        if _UNKNOWN_PATTERN.search(prompt):
            extraction.confidence = min(extraction.confidence, 0.6)
            if "unknown" not in extraction.unknown_fields:
                extraction.unknown_fields.append("unknown")

        if extraction.is_ambiguous and extraction.confidence > 0.7:
            extraction.confidence = 0.7

        return extraction
