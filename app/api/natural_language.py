"""Natural-language intake endpoint using Instructor + PydanticAI orchestration."""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlmodel import Session

from app.db.session import get_session
from app.llm.orchestrator import NaturalLanguageOrchestrator
from app.schemas.nl_orchestration import NaturalLanguageIntakeRequest, NaturalLanguageIntakeResponse
from app.services.errors import WorkflowServiceError
from app.services.intake_workflow_service import IntakeSessionNotFoundError

router = APIRouter(prefix="/intake", tags=["intake"])


@router.post("/nl", response_model=NaturalLanguageIntakeResponse)
def process_natural_language_intake(
    request: NaturalLanguageIntakeRequest,
    session: Session = Depends(get_session),
) -> NaturalLanguageIntakeResponse:
    """Process natural-language prompt through extraction and deterministic services."""

    orchestrator = NaturalLanguageOrchestrator()
    try:
        return orchestrator.orchestrate(session, request)
    except IntakeSessionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except WorkflowServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"message": str(exc), "stage": exc.stage, "details": exc.details},
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)) from exc
