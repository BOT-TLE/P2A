"""Intake API endpoints for analyze, clarify, and commit flows."""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlmodel import Session

from app.db.session import get_session
from app.schemas.intake_flow import (
    IntakeAnalyzeRequest,
    IntakeAnalyzeResponse,
    IntakeClarifyRequest,
    IntakeCommitRequest,
    IntakeCommitResponse,
    IntakePreviewRequest,
    IntakePreviewResponse,
)
from app.services.intake_workflow_service import IntakeSessionNotFoundError, IntakeWorkflowService
from app.services.errors import WorkflowServiceError

router = APIRouter(prefix="/intake", tags=["intake"])


@router.post("/analyze", response_model=IntakeAnalyzeResponse)
def analyze_intake(
    payload: IntakeAnalyzeRequest,
    session: Session = Depends(get_session),
) -> IntakeAnalyzeResponse:
    """Analyze structured payload and open an intake session."""

    service = IntakeWorkflowService()
    try:
        return service.analyze(session, payload)
    except WorkflowServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"message": str(exc), "stage": exc.stage, "details": exc.details},
        ) from exc


@router.post("/clarify", response_model=IntakeAnalyzeResponse)
def clarify_intake(
    request: IntakeClarifyRequest,
    session: Session = Depends(get_session),
) -> IntakeAnalyzeResponse:
    """Apply clarification answers and recompute decision state."""

    service = IntakeWorkflowService()
    try:
        return service.clarify(session, request)
    except IntakeSessionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except WorkflowServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"message": str(exc), "stage": exc.stage, "details": exc.details},
        ) from exc


@router.post("/commit", response_model=IntakeCommitResponse)
def commit_intake(
    request: IntakeCommitRequest,
    session: Session = Depends(get_session),
) -> IntakeCommitResponse:
    """Commit final enrollment records when session is fully resolvable."""

    service = IntakeWorkflowService()
    try:
        return service.commit(session, request)
    except IntakeSessionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except WorkflowServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"message": str(exc), "stage": exc.stage, "details": exc.details},
        ) from exc


@router.post("/preview", response_model=IntakePreviewResponse)
def preview_intake(
    request: IntakePreviewRequest,
    session: Session = Depends(get_session),
) -> IntakePreviewResponse:
    """Generate deterministic write-plan preview without committing business tables."""

    service = IntakeWorkflowService()
    try:
        return service.preview(session, request)
    except IntakeSessionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except WorkflowServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"message": str(exc), "stage": exc.stage, "details": exc.details},
        ) from exc
