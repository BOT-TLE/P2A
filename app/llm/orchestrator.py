"""PydanticAI orchestration layer for natural-language intake handling."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field
from pydantic_ai import Agent, RunContext
from pydantic_ai.models import Model
from sqlmodel import Session

from app.schemas.enrollment_decision import DecisionClarificationItem, StudentIntakePayload
from app.schemas.intake_flow import IntakeAnalyzeResponse, IntakeClarifyRequest, IntakeCommitRequest, IntakeCommitResponse
from app.schemas.nl_orchestration import (
    NaturalLanguageIntakeRequest,
    NaturalLanguageIntakeResponse,
    StudentIntakeExtraction,
)
from app.services.intake_workflow_service import IntakeWorkflowService

from .extractor import InstructorExtractionService
from .provider import AzureOpenAIProvider


class NaturalLanguageAgentOutput(BaseModel):
    """Final high-level outcome reported by the orchestration agent."""

    action: Literal["clarification_required", "analyzed", "committed"] = "analyzed"
    message: str = "Processed natural-language intake request."


@dataclass
class NaturalLanguageAgentDeps:
    """Runtime dependencies/state available to PydanticAI tools."""

    db_session: Session
    request: NaturalLanguageIntakeRequest
    workflow_service: IntakeWorkflowService
    extraction_service: InstructorExtractionService
    extraction: StudentIntakeExtraction | None = None
    analyze_response: IntakeAnalyzeResponse | None = None
    commit_response: IntakeCommitResponse | None = None
    precheck_clarification_items: list[DecisionClarificationItem] = field(default_factory=list)
    precheck_warnings: list[str] = field(default_factory=list)


class NaturalLanguageOrchestrator:
    """Thin orchestration around deterministic intake workflow services."""

    def __init__(
        self,
        provider: AzureOpenAIProvider | None = None,
        extraction_service: InstructorExtractionService | None = None,
        workflow_service: IntakeWorkflowService | None = None,
        model: Model | str | None = None,
    ) -> None:
        """Initialize orchestrator with configured AI provider and deterministic services."""

        self.provider = provider or AzureOpenAIProvider()
        self.extraction_service = extraction_service or InstructorExtractionService(
            provider=self.provider
        )
        self.workflow_service = workflow_service or IntakeWorkflowService()
        model_instance: Model | str = model or self.provider.build_pydantic_ai_model()

        self.agent = Agent[
            NaturalLanguageAgentDeps,
            NaturalLanguageAgentOutput,
        ](
            model=model_instance,
            deps_type=NaturalLanguageAgentDeps,
            output_type=NaturalLanguageAgentOutput,
            retries=2,
            system_prompt=(
                "You orchestrate deterministic intake services. "
                "Always call extract_prompt first unless clarification answers are being applied to an existing session. "
                "Then call analyze_structured_payload or answer_clarifications as appropriate. "
                "Call commit_session only when auto_commit is true and analysis is commit-allowed. "
                "Never invent missing business values."
            ),
        )
        self._register_tools()

    def orchestrate(
        self,
        db_session: Session,
        request: NaturalLanguageIntakeRequest,
    ) -> NaturalLanguageIntakeResponse:
        """Run natural-language orchestration and return API-facing response."""

        deps = NaturalLanguageAgentDeps(
            db_session=db_session,
            request=request,
            workflow_service=self.workflow_service,
            extraction_service=self.extraction_service,
        )
        run_result = self.agent.run_sync(
            request.prompt,
            deps=deps,
        )

        return self._build_response(deps=deps, agent_output=run_result.output)

    async def orchestrate_async(
        self,
        db_session: Session,
        request: NaturalLanguageIntakeRequest,
    ) -> NaturalLanguageIntakeResponse:
        """Async orchestration variant for async route handlers."""

        deps = NaturalLanguageAgentDeps(
            db_session=db_session,
            request=request,
            workflow_service=self.workflow_service,
            extraction_service=self.extraction_service,
        )
        run_result = await self.agent.run(
            request.prompt,
            deps=deps,
        )

        return self._build_response(deps=deps, agent_output=run_result.output)

    def _register_tools(self) -> None:
        """Register orchestration tools that wrap deterministic service methods."""

        @self.agent.tool(name="extract_prompt")
        def extract_prompt(ctx: RunContext[NaturalLanguageAgentDeps]) -> StudentIntakeExtraction:
            """Extract structured intake fields from natural language prompt using Instructor."""

            if ctx.deps.extraction is None:
                ctx.deps.extraction = ctx.deps.extraction_service.extract(ctx.deps.request.prompt)
            return ctx.deps.extraction

        @self.agent.tool(name="analyze_structured_payload")
        def analyze_structured_payload(
            ctx: RunContext[NaturalLanguageAgentDeps],
        ) -> IntakeAnalyzeResponse | dict[str, Any]:
            """Normalize extracted values and run deterministic intake analysis."""

            if ctx.deps.request.session_id and ctx.deps.analyze_response is not None:
                return ctx.deps.analyze_response

            extraction = ctx.deps.extraction or ctx.deps.extraction_service.extract(
                ctx.deps.request.prompt
            )
            ctx.deps.extraction = extraction

            payload = self._build_payload_from_extraction(
                db_session=ctx.deps.db_session,
                extraction=extraction,
                warnings_out=ctx.deps.precheck_warnings,
                clarification_out=ctx.deps.precheck_clarification_items,
            )
            if payload is None:
                return {
                    "clarification_items": [item.model_dump() for item in ctx.deps.precheck_clarification_items],
                    "warnings": list(ctx.deps.precheck_warnings),
                }

            ctx.deps.analyze_response = ctx.deps.workflow_service.analyze(
                ctx.deps.db_session,
                payload,
            )
            return ctx.deps.analyze_response

        @self.agent.tool(name="answer_clarifications")
        def answer_clarifications(
            ctx: RunContext[NaturalLanguageAgentDeps],
        ) -> IntakeAnalyzeResponse | None:
            """Apply structured clarification answers to an existing intake session."""

            session_id = ctx.deps.request.session_id
            answers = ctx.deps.request.clarification_answers
            if session_id is None or not answers:
                return None

            ctx.deps.analyze_response = ctx.deps.workflow_service.clarify(
                ctx.deps.db_session,
                IntakeClarifyRequest(session_id=session_id, answers=answers),
            )
            return ctx.deps.analyze_response

        @self.agent.tool(name="commit_session")
        def commit_session(
            ctx: RunContext[NaturalLanguageAgentDeps],
        ) -> IntakeCommitResponse | dict[str, Any]:
            """Commit intake session when deterministic analysis indicates commit is safe."""

            if not ctx.deps.request.auto_commit:
                return {"committed": False, "reason": "auto_commit_disabled"}

            analyze_response = ctx.deps.analyze_response
            if analyze_response is None or not analyze_response.commit_allowed:
                return {"committed": False, "reason": "commit_not_allowed"}

            ctx.deps.commit_response = ctx.deps.workflow_service.commit(
                ctx.deps.db_session,
                IntakeCommitRequest(session_id=analyze_response.session_id),
            )
            return ctx.deps.commit_response

    def _build_payload_from_extraction(
        self,
        db_session: Session,
        extraction: StudentIntakeExtraction,
        warnings_out: list[str],
        clarification_out: list[DecisionClarificationItem],
    ) -> StudentIntakePayload | None:
        """Convert extraction to structured payload or produce pre-analysis clarifications."""

        if extraction.is_ambiguous or extraction.confidence < 0.45:
            clarification_out.append(
                DecisionClarificationItem(
                    field_key="grade",
                    question_text=(
                        extraction.ambiguity_reason
                        or "Could you clarify the student's grade/class (1-12)?"
                    ),
                    allowed_options=[str(code) for code in range(1, 13)],
                    default_value=None,
                )
            )
            warnings_out.append("Extraction was ambiguous; commit flow is paused pending clarification.")
            return None

        if not extraction.student_name:
            clarification_out.append(
                DecisionClarificationItem(
                    field_key="student_name",
                    question_text="What is the student's name?",
                    allowed_options=[],
                    default_value=None,
                )
            )
        if extraction.grade is None:
            clarification_out.append(
                DecisionClarificationItem(
                    field_key="grade",
                    question_text="What is the student's grade/class (1-12)?",
                    allowed_options=[str(code) for code in range(1, 13)],
                    default_value=None,
                )
            )

        academic_year_code = extraction.academic_year_code
        if not academic_year_code:
            academic_year_code = self.workflow_service.resolve_default_academic_year_code(db_session)
            active_codes = self.workflow_service.list_active_academic_year_codes(db_session)
            if academic_year_code:
                warnings_out.append(
                    f"Defaulted academic_year_code to active year '{academic_year_code}'."
                )
            else:
                clarification_out.append(
                    DecisionClarificationItem(
                        field_key="academic_year_code",
                        question_text="Which academic year should be used?",
                        allowed_options=active_codes,
                        default_value=active_codes[0] if len(active_codes) == 1 else None,
                    )
                )

        if clarification_out:
            return None

        assert extraction.student_name is not None
        assert extraction.grade is not None
        assert academic_year_code is not None

        return StudentIntakePayload(
            student_name=extraction.student_name,
            grade=extraction.grade,
            academic_year_code=academic_year_code,
            writing_instrument=extraction.writing_instrument,
            stream_code=extraction.stream_code,
            elective_choices=extraction.elective_choices,
        )

    def _build_response(
        self,
        deps: NaturalLanguageAgentDeps,
        agent_output: NaturalLanguageAgentOutput,
    ) -> NaturalLanguageIntakeResponse:
        """Compose API response from tool execution state and agent summary output."""

        if deps.precheck_clarification_items:
            return NaturalLanguageIntakeResponse(
                extraction=deps.extraction or StudentIntakeExtraction(),
                session_id=None,
                normalized_payload=None,
                clarification_items=deps.precheck_clarification_items,
                commit_allowed=False,
                committed=False,
                warnings=deps.precheck_warnings,
                message=agent_output.message,
            )

        analyze_response = deps.analyze_response
        commit_response = deps.commit_response

        if analyze_response is None:
            return NaturalLanguageIntakeResponse(
                extraction=deps.extraction or StudentIntakeExtraction(),
                message=agent_output.message,
            )

        return NaturalLanguageIntakeResponse(
            extraction=deps.extraction or StudentIntakeExtraction(),
            session_id=analyze_response.session_id,
            normalized_payload=analyze_response.normalized_payload,
            clarification_items=analyze_response.clarification_items,
            commit_allowed=analyze_response.commit_allowed,
            committed=commit_response.committed if commit_response else False,
            student_id=commit_response.student_id if commit_response else None,
            enrollment_id=commit_response.enrollment_id if commit_response else None,
            warnings=[*deps.precheck_warnings, *analyze_response.warnings],
            defaults_applied=analyze_response.defaults_applied,
            applied_rule_codes=analyze_response.applied_rule_codes,
            message=agent_output.message,
        )
