"""Phase 6 UI tests for local auth, preview safety, and approval-gated commit."""

from __future__ import annotations

import asyncio
import re

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

import app.ui.router as ui_router_module
from app.core.config import get_settings
from app.main import app
from app.models.transactional import Enrollment, EnrollmentSubject, Student
from app.schemas.enrollment_decision import DecisionClarificationItem, StudentIntakePayload
from app.schemas.nl_orchestration import (
    NaturalLanguageIntakeRequest,
    NaturalLanguageIntakeResponse,
    StudentIntakeExtraction,
)
from app.services.errors import WorkflowCommitError
from app.services.intake_workflow_service import IntakeWorkflowService

pytestmark = pytest.mark.e2e


def _extract_hidden_input(html: str, field_name: str) -> str | None:
    """Return hidden input value by field name from rendered HTML."""

    pattern = rf'name="{re.escape(field_name)}" value="([^"]+)"'
    match = re.search(pattern, html)
    return match.group(1) if match else None


def _login(client: TestClient, username: str = "admin", password: str = "admin123"):
    """Login helper for local UI session-based auth tests."""

    return client.post(
        "/ui/login",
        data={"username": username, "password": password},
        follow_redirects=False,
    )


@pytest.fixture
def fake_ui_orchestrator(monkeypatch):
    """Patch UI orchestrator factory with deterministic local fake implementation."""

    workflow_service = IntakeWorkflowService()

    class _FakeOrchestrator:
        async def orchestrate_async(
            self,
            db_session: Session,
            request: NaturalLanguageIntakeRequest,
        ) -> NaturalLanguageIntakeResponse:
            return self.orchestrate(db_session, request)

        def orchestrate(
            self,
            db_session: Session,
            request: NaturalLanguageIntakeRequest,
        ) -> NaturalLanguageIntakeResponse:
            prompt = request.prompt.lower()

            if "ravi" in prompt and "class 6" in prompt:
                extraction = StudentIntakeExtraction(
                    student_name="Ravi",
                    grade=6,
                    confidence=0.95,
                    is_ambiguous=False,
                )
                payload = StudentIntakePayload(
                    student_name="Ravi",
                    grade=6,
                    academic_year_code="2026-2027",
                    writing_instrument=None,
                    stream_code=None,
                    elective_choices=[],
                )
            elif "chirayu" in prompt and "class 10" in prompt:
                extraction = StudentIntakeExtraction(
                    student_name="Chirayu",
                    grade=10,
                    confidence=0.95,
                    is_ambiguous=False,
                )
                payload = StudentIntakePayload(
                    student_name="Chirayu",
                    grade=10,
                    academic_year_code="2026-2027",
                    writing_instrument=None,
                    stream_code=None,
                    elective_choices=[],
                )
            elif "class 11" in prompt and "stream" in prompt:
                extraction = StudentIntakeExtraction(
                    student_name="Aarav",
                    grade=11,
                    confidence=0.9,
                    is_ambiguous=False,
                )
                payload = StudentIntakePayload(
                    student_name="Aarav",
                    grade=11,
                    academic_year_code="2026-2027",
                    writing_instrument="pen",
                    stream_code=None,
                    elective_choices=[],
                )
            elif "shikha" in prompt and "class 11" in prompt:
                extraction = StudentIntakeExtraction(
                    student_name="Shikha",
                    grade=11,
                    academic_year_code="2023-2024",
                    writing_instrument="pen",
                    stream_code="SCIENCE",
                    elective_choices=["BIOLOGY", "CHEMISTRY"],
                    confidence=0.82,
                    is_ambiguous=False,
                )
                payload = StudentIntakePayload(
                    student_name="Shikha",
                    grade=11,
                    academic_year_code="2023-2024",
                    writing_instrument="pen",
                    stream_code="SCIENCE",
                    elective_choices=["BIOLOGY", "CHEMISTRY"],
                )
            else:
                extraction = StudentIntakeExtraction(
                    student_name="Student",
                    grade=6,
                    confidence=0.7,
                    is_ambiguous=False,
                )
                payload = StudentIntakePayload(
                    student_name="Student",
                    grade=6,
                    academic_year_code="2026-2027",
                    writing_instrument=None,
                    stream_code=None,
                    elective_choices=[],
                )

            analyze = workflow_service.analyze(db_session, payload)
            return NaturalLanguageIntakeResponse(
                extraction=extraction,
                session_id=analyze.session_id,
                normalized_payload=analyze.normalized_payload,
                clarification_items=analyze.clarification_items,
                commit_allowed=analyze.commit_allowed,
                committed=False,
                student_id=None,
                enrollment_id=None,
                warnings=analyze.warnings,
                defaults_applied=analyze.defaults_applied,
                applied_rule_codes=analyze.applied_rule_codes,
                message="Fake UI orchestration response",
            )

    monkeypatch.setattr(ui_router_module, "_build_orchestrator", lambda: _FakeOrchestrator())


def test_ui_unauthenticated_access_redirects_to_login(api_client: TestClient) -> None:
    """All /ui routes should redirect to /ui/login when not authenticated."""

    response = api_client.get("/ui", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/ui/login"


def test_ui_login_success_and_failure(api_client: TestClient) -> None:
    """UI login should fail with bad credentials and succeed with configured local credentials."""

    failed = _login(api_client, username="admin", password="wrong")
    assert failed.status_code == 401
    assert "Invalid username or password." in failed.text

    success = _login(api_client)
    assert success.status_code == 303
    assert success.headers["location"] == "/ui"

    dashboard = api_client.get("/ui")
    assert dashboard.status_code == 200
    assert "Conversation" in dashboard.text
    assert "Prompt Composer" in dashboard.text


def test_ui_chat_thread_renders_user_and_assistant_messages(
    api_client: TestClient,
    fake_ui_orchestrator,
) -> None:
    """Analyze flow should render user + assistant message thread bubbles."""

    _login(api_client)
    response = api_client.post(
        "/ui/analyze",
        data={"prompt": "Ravi is in class 6"},
    )

    assert response.status_code == 200
    assert "bubble user user_prompt" in response.text
    assert "bubble assistant assistant_interpretation" in response.text
    assert "Here is what I understood from your prompt." in response.text


def test_ui_conversational_follow_up_updates_active_session(
    api_client: TestClient,
    test_engine,
    fake_ui_orchestrator,
) -> None:
    """Short follow-up prompt should map to pending clarification and stay in same session."""

    _login(api_client)
    first = api_client.post(
        "/ui/analyze",
        data={"prompt": "Chirayu is in class 10"},
    )
    assert first.status_code == 200
    first_session_id = _extract_hidden_input(first.text, "session_id")
    assert first_session_id is not None
    assert "I found the core details but still need clarifications before commit." in first.text

    follow_up = api_client.post(
        "/ui/analyze",
        data={"prompt": "Select French as elective"},
    )
    assert follow_up.status_code == 200
    second_session_id = _extract_hidden_input(follow_up.text, "session_id")
    assert second_session_id == first_session_id
    assert "I applied your follow-up message to the active clarification flow and regenerated preview." in follow_up.text
    assert "Ready To Commit" in follow_up.text

    with Session(test_engine) as assertion_session:
        assert assertion_session.exec(select(Student)).all() == []
        assert assertion_session.exec(select(Enrollment)).all() == []
        assert assertion_session.exec(select(EnrollmentSubject)).all() == []


def test_ui_conversational_follow_up_without_field_mapping_keeps_same_session(
    api_client: TestClient,
    fake_ui_orchestrator,
) -> None:
    """Unmapped follow-up should keep active session rather than creating a new one."""

    _login(api_client)
    first = api_client.post(
        "/ui/analyze",
        data={"prompt": "Chirayu is in class 10"},
    )
    assert first.status_code == 200
    first_session_id = _extract_hidden_input(first.text, "session_id")
    assert first_session_id is not None

    follow_up = api_client.post(
        "/ui/analyze",
        data={"prompt": "please continue"},
    )
    assert follow_up.status_code == 200
    second_session_id = _extract_hidden_input(follow_up.text, "session_id")
    assert second_session_id == first_session_id
    assert (
        "I kept this in the same conversation, but your follow-up did not map to a concrete field update yet."
        in follow_up.text
    )


def test_ui_presession_clarification_follow_up_opens_review_session(
    api_client: TestClient,
    test_engine,
    monkeypatch,
) -> None:
    """Pre-session clarification turns should stay conversational and open review once required fields are provided."""

    class _PreSessionOrchestrator:
        class _ExtractionService:
            def extract(self, prompt: str) -> StudentIntakeExtraction:
                lowered = prompt.lower()
                return StudentIntakeExtraction(
                    student_name="Chirayu" if "chirayu" in lowered else None,
                    grade=12 if "12" in lowered else None,
                    academic_year_code="2026-2027" if "2026-2027" in prompt else None,
                    confidence=0.9,
                    is_ambiguous=False,
                )

        def __init__(self) -> None:
            self.extraction_service = self._ExtractionService()

        async def orchestrate_async(
            self,
            db_session: Session,
            request: NaturalLanguageIntakeRequest,
        ) -> NaturalLanguageIntakeResponse:
            return self.orchestrate(db_session, request)

        def orchestrate(
            self,
            db_session: Session,
            request: NaturalLanguageIntakeRequest,
        ) -> NaturalLanguageIntakeResponse:
            return NaturalLanguageIntakeResponse(
                extraction=StudentIntakeExtraction(
                    student_name="Chirayu",
                    grade=12,
                    confidence=0.9,
                    is_ambiguous=False,
                ),
                session_id=None,
                clarification_items=[
                    DecisionClarificationItem(
                        field_key="academic_year_code",
                        question_text="Which academic year should be used?",
                        allowed_options=["2026-2027"],
                        default_value="2026-2027",
                    )
                ],
                commit_allowed=False,
                committed=False,
                warnings=["Academic year is required before opening review session."],
                message="Need academic year first.",
            )

    monkeypatch.setattr(ui_router_module, "_build_orchestrator", lambda: _PreSessionOrchestrator())
    _login(api_client)

    first = api_client.post(
        "/ui/analyze",
        data={"prompt": "Please add chirayu who is in class 12 and ask for required details"},
    )
    assert first.status_code == 200
    assert "I need clarification before a review session can be opened." in first.text
    assert "Which academic year should be used?" in first.text
    assert _extract_hidden_input(first.text, "session_id") is None

    follow_up = api_client.post(
        "/ui/analyze",
        data={"prompt": "Use academic year 2026-2027"},
    )
    assert follow_up.status_code == 200
    second_session_id = _extract_hidden_input(follow_up.text, "session_id")
    assert second_session_id is not None
    assert "Select a stream for grade 11/12 enrollment." in follow_up.text

    with Session(test_engine) as assertion_session:
        assert assertion_session.exec(select(Student)).all() == []
        assert assertion_session.exec(select(Enrollment)).all() == []
        assert assertion_session.exec(select(EnrollmentSubject)).all() == []


def test_ui_summary_follow_up_returns_session_summary_not_mapping_error(
    api_client: TestClient,
    fake_ui_orchestrator,
) -> None:
    """Summary-type follow-up should return a recap from active preview state."""

    _login(api_client)
    first = api_client.post(
        "/ui/analyze",
        data={"prompt": "Ravi is in class 6"},
    )
    assert first.status_code == 200
    assert _extract_hidden_input(first.text, "session_id") is not None

    summary = api_client.post(
        "/ui/analyze",
        data={"prompt": "Can you summarize what you will write to the database?"},
    )
    assert summary.status_code == 200
    assert "Here is the current review summary from deterministic preview." in summary.text
    assert "Commit Eligibility: ready for approval and commit" in summary.text
    assert "did not map to a concrete field update yet" not in summary.text


def test_ui_analyze_is_read_only_for_business_tables(
    api_client: TestClient,
    test_engine,
    fake_ui_orchestrator,
) -> None:
    """Analyze + preview must not mutate core business tables before explicit commit."""

    _login(api_client)
    response = api_client.post(
        "/ui/analyze",
        data={"prompt": "Ravi is in class 6"},
    )

    assert response.status_code == 200
    assert "The preview is ready. No business-table writes have been made yet." in response.text
    assert "Proposed DB Changes" in response.text
    assert _extract_hidden_input(response.text, "session_id") is not None

    with Session(test_engine) as assertion_session:
        assert assertion_session.exec(select(Student)).all() == []
        assert assertion_session.exec(select(Enrollment)).all() == []
        assert assertion_session.exec(select(EnrollmentSubject)).all() == []


def test_ui_clarification_regenerates_preview_without_commit(
    api_client: TestClient,
    test_engine,
    fake_ui_orchestrator,
) -> None:
    """Clarification answers should update preview state but still avoid business writes."""

    _login(api_client)
    analyze = api_client.post(
        "/ui/analyze",
        data={"prompt": "Chirayu is in class 10"},
    )
    assert analyze.status_code == 200
    assert "Clarifications Needed" in analyze.text
    assert 'name="answer__elective_choices"' in analyze.text
    session_id = _extract_hidden_input(analyze.text, "session_id")
    assert session_id is not None

    clarify = api_client.post(
        "/ui/clarify",
        data={
            "session_id": session_id,
            "prompt": "Chirayu is in class 10",
            "answer__elective_choices": "FRENCH",
        },
    )
    assert clarify.status_code == 200
    assert "Clarifications applied. The preview is ready for approval." in clarify.text
    assert "FRENCH" in clarify.text

    with Session(test_engine) as assertion_session:
        assert assertion_session.exec(select(Student)).all() == []
        assert assertion_session.exec(select(Enrollment)).all() == []
        assert assertion_session.exec(select(EnrollmentSubject)).all() == []


def test_ui_commit_requires_approval_and_valid_state(
    api_client: TestClient,
    test_engine,
    fake_ui_orchestrator,
) -> None:
    """Commit should be blocked without approval and blocked when state is not commit-eligible."""

    _login(api_client)

    ravi_analyze = api_client.post(
        "/ui/analyze",
        data={"prompt": "Ravi is in class 6"},
    )
    ravi_session_id = _extract_hidden_input(ravi_analyze.text, "session_id")
    assert ravi_session_id is not None

    missing_approval = api_client.post(
        "/ui/commit",
        data={
            "session_id": ravi_session_id,
            "prompt": "Ravi is in class 6",
        },
    )
    assert missing_approval.status_code == 200
    assert "Approval checkbox is required before commit." in missing_approval.text

    class11_analyze = api_client.post(
        "/ui/analyze",
        data={"prompt": "Class 11 student without stream"},
    )
    class11_session_id = _extract_hidden_input(class11_analyze.text, "session_id")
    assert class11_session_id is not None

    blocked_state = api_client.post(
        "/ui/commit",
        data={
            "session_id": class11_session_id,
            "prompt": "Class 11 student without stream",
            "approval_confirmed": "on",
        },
    )
    assert blocked_state.status_code == 200
    assert "Commit not allowed until required clarifications are resolved." in blocked_state.text

    with Session(test_engine) as assertion_session:
        assert assertion_session.exec(select(Student)).all() == []
        assert assertion_session.exec(select(Enrollment)).all() == []
        assert assertion_session.exec(select(EnrollmentSubject)).all() == []


def test_ui_successful_commit_writes_expected_rows_and_result(
    api_client: TestClient,
    test_engine,
    fake_ui_orchestrator,
) -> None:
    """Approved commit should write business rows and render post-commit success summary."""

    _login(api_client)
    analyze = api_client.post(
        "/ui/analyze",
        data={"prompt": "Ravi is in class 6"},
    )
    session_id = _extract_hidden_input(analyze.text, "session_id")
    assert session_id is not None

    commit = api_client.post(
        "/ui/commit",
        data={
            "session_id": session_id,
            "prompt": "Ravi is in class 6",
            "approval_confirmed": "on",
        },
    )
    assert commit.status_code == 200
    assert "Commit completed successfully. Student, enrollment, and subjects were updated." in commit.text
    assert "Commit Success" in commit.text
    assert "Commit completed successfully." in commit.text

    with Session(test_engine) as assertion_session:
        assert len(assertion_session.exec(select(Student)).all()) == 1
        assert len(assertion_session.exec(select(Enrollment)).all()) == 1


def test_ui_new_session_clears_conversational_state(
    api_client: TestClient,
    fake_ui_orchestrator,
) -> None:
    """New session route should clear prior chat thread and active state."""

    _login(api_client)
    analyze = api_client.post(
        "/ui/analyze",
        data={"prompt": "Ravi is in class 6"},
    )
    assert analyze.status_code == 200
    assert "bubble user user_prompt" in analyze.text

    reset = api_client.get("/ui/new-session", follow_redirects=False)
    assert reset.status_code == 303
    assert reset.headers["location"] == "/ui"

    dashboard = api_client.get("/ui")
    assert dashboard.status_code == 200
    assert "Start by entering a natural-language prompt." in dashboard.text


def test_existing_api_flow_still_operates_after_ui_addition(api_client: TestClient) -> None:
    """Existing intake API endpoints should remain operational after UI integration."""

    response = api_client.post(
        "/intake/analyze",
        json={
            "student_name": "Ravi",
            "grade": 6,
            "academic_year_code": "2026-2027",
            "writing_instrument": None,
            "stream_code": None,
            "elective_choices": [],
        },
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["session_id"] is not None
    assert payload["commit_allowed"] is True

    preview = api_client.post(
        "/intake/preview",
        json={"session_id": payload["session_id"]},
    )
    assert preview.status_code == 200
    preview_payload = preview.json()
    assert preview_payload["session_id"] == payload["session_id"]


def test_unknown_year_and_stream_in_extraction_stays_graceful_and_blocks_commit(
    api_client: TestClient,
    test_engine,
    fake_ui_orchestrator,
) -> None:
    """Unknown extracted academic year/stream should produce warnings + clarifications, not 500."""

    _login(api_client)
    response = api_client.post(
        "/ui/analyze",
        data={"prompt": "Add data for Shikha who is class 11, fill related details by yourself"},
    )
    assert response.status_code == 200
    assert "Unknown stream_code &#39;SCIENCE&#39; for grade 11." in response.text
    assert "2026-2027" in response.text
    assert "Needs Clarification" in response.text

    session_id = _extract_hidden_input(response.text, "session_id")
    assert session_id is not None

    blocked_commit = api_client.post(
        "/ui/commit",
        data={
            "session_id": session_id,
            "prompt": "Add data for Shikha who is class 11, fill related details by yourself",
            "approval_confirmed": "on",
        },
    )
    assert blocked_commit.status_code == 200
    assert "Commit not allowed until required clarifications are resolved." in blocked_commit.text

    with Session(test_engine) as assertion_session:
        assert assertion_session.exec(select(Student)).all() == []
        assert assertion_session.exec(select(Enrollment)).all() == []
        assert assertion_session.exec(select(EnrollmentSubject)).all() == []


def test_ui_shows_friendly_error_panel_instead_of_internal_server_error(
    api_client: TestClient,
    fake_ui_orchestrator,
) -> None:
    """Invalid clarification payload should render a friendly panel, not generic 500 text."""

    _login(api_client)
    analyze = api_client.post(
        "/ui/analyze",
        data={"prompt": "Ravi is in class 6"},
    )
    assert analyze.status_code == 200
    session_id = _extract_hidden_input(analyze.text, "session_id")
    assert session_id is not None

    response = api_client.post(
        "/ui/clarify",
        data={
            "session_id": session_id,
            "prompt": "Ravi is in class 6",
            "answer__grade": "eleven-ish",
        },
    )
    assert response.status_code == 200
    assert "Review Flow Error" in response.text
    assert "Grade clarification must be a number from 1 to 12." in response.text
    assert "No business-table writes were performed." in response.text
    assert "Internal server error." not in response.text


def test_ui_logs_include_stage_and_session_id_for_diagnostics(
    api_client: TestClient,
    monkeypatch,
    fake_ui_orchestrator,
) -> None:
    """Structured UI diagnostics logs should include stage and session id fields."""

    captured_events: list[tuple[str, str | None]] = []

    def _capture_log_stage(*, stage: str, session_id=None, payload=None) -> None:
        captured_events.append((stage, str(session_id) if session_id else None))

    monkeypatch.setattr(ui_router_module, "_log_stage", _capture_log_stage)
    _login(api_client)

    analyze = api_client.post(
        "/ui/analyze",
        data={"prompt": "Ravi is in class 6"},
    )
    assert analyze.status_code == 200
    session_id = _extract_hidden_input(analyze.text, "session_id")
    assert session_id is not None

    _ = api_client.post(
        "/ui/clarify",
        data={
            "session_id": session_id,
            "prompt": "Ravi is in class 6",
            "answer__grade": "bad-grade",
        },
    )

    assert ("ui.analyze.request", None) in captured_events
    assert ("ui.clarify.request", session_id) in captured_events
    assert any(stage == "ui.analyze.preview" and sid == session_id for stage, sid in captured_events)


def test_ui_commit_failure_is_rendered_gracefully(
    api_client: TestClient,
    monkeypatch,
    fake_ui_orchestrator,
) -> None:
    """Commit transaction failure should render friendly error panel rather than HTTP 500."""

    _login(api_client)
    analyze = api_client.post(
        "/ui/analyze",
        data={"prompt": "Ravi is in class 6"},
    )
    assert analyze.status_code == 200
    session_id = _extract_hidden_input(analyze.text, "session_id")
    assert session_id is not None

    def _raise_commit_error(self, session, request):  # noqa: ANN001
        raise WorkflowCommitError(
            "Simulated commit transaction failure for test.",
            stage="ui.commit.transaction",
            session_id=None,
            retry_safe=True,
            business_tables_written=False,
        )

    monkeypatch.setattr(IntakeWorkflowService, "commit", _raise_commit_error)
    response = api_client.post(
        "/ui/commit",
        data={
            "session_id": session_id,
            "prompt": "Ravi is in class 6",
            "approval_confirmed": "on",
        },
    )

    assert response.status_code == 200
    assert "Review Flow Error" in response.text
    assert "Simulated commit transaction failure for test." in response.text
    assert "No business-table writes were performed." in response.text
    assert "Internal server error." not in response.text


def test_ui_analyze_timeout_renders_friendly_error(
    api_client: TestClient,
    monkeypatch,
) -> None:
    """LLM/orchestration timeout should return a friendly recoverable UI error panel."""

    class _SlowOrchestrator:
        async def orchestrate_async(
            self,
            db_session: Session,
            request: NaturalLanguageIntakeRequest,
        ) -> NaturalLanguageIntakeResponse:
            await asyncio.sleep(0.08)
            return NaturalLanguageIntakeResponse(
                extraction=StudentIntakeExtraction(),
                commit_allowed=False,
                committed=False,
                message="slow",
            )

    patched_settings = get_settings().model_copy(
        update={"ui_orchestration_timeout_seconds": 0.01}
    )
    app.dependency_overrides[get_settings] = lambda: patched_settings
    monkeypatch.setattr(ui_router_module, "_build_orchestrator", lambda: _SlowOrchestrator())
    try:
        _login(api_client)
        response = api_client.post(
            "/ui/analyze",
            data={"prompt": "Ravi is in class 6"},
        )
    finally:
        app.dependency_overrides.pop(get_settings, None)

    assert response.status_code == 200
    assert "Review Flow Error" in response.text
    assert "Analysis timed out while contacting the extraction/orchestration model." in response.text
    assert "No business-table writes were performed." in response.text
