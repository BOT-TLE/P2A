"""Server-rendered local review UI with approval-gated commit flow."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from pathlib import Path
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlmodel import Session, select

from app.core.config import Settings, get_settings
from app.db.session import get_session
from app.llm.orchestrator import NaturalLanguageOrchestrator
from app.models.audit import ClarificationItem, IntakeSession
from app.models.common import ClarificationStatus, IntakeSessionStatus
from app.schemas.enrollment_decision import StudentIntakePayload
from app.schemas.intake_flow import (
    IntakeClarifyRequest,
    IntakeCommitRequest,
    IntakePreviewRequest,
    IntakePreviewResponse,
)
from app.schemas.nl_orchestration import NaturalLanguageIntakeRequest, StudentIntakeExtraction
from app.services.errors import WorkflowServiceError
from app.services.intake_workflow_service import IntakeSessionNotFoundError, IntakeWorkflowService
from app.ui.state_store import get_or_create_conversation_id, get_state, reset_state

router = APIRouter(prefix="/ui", tags=["ui"])
templates = Jinja2Templates(
    directory=str(Path(__file__).resolve().parents[1] / "templates")
)
logger = logging.getLogger("app.ui.review")
logger.setLevel(logging.INFO)
if not logger.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    )
    logger.addHandler(_handler)
logger.propagate = False
_MAX_CHAT_MESSAGES = 80
_ACADEMIC_YEAR_PATTERN = re.compile(r"\b(?P<start>\d{4})[-/](?P<end>\d{2,4})\b")


def _build_orchestrator() -> NaturalLanguageOrchestrator:
    """Build NL orchestrator instance for UI prompt analysis."""

    return NaturalLanguageOrchestrator()


async def _extract_follow_up_with_timeout(
    *,
    orchestrator: NaturalLanguageOrchestrator,
    prompt: str,
    timeout_seconds: float,
) -> StudentIntakeExtraction:
    """Run extraction in a worker thread with timeout to avoid hung UI requests."""

    return await asyncio.wait_for(
        asyncio.to_thread(orchestrator.extraction_service.extract, prompt),
        timeout=timeout_seconds,
    )


def _is_authenticated(request: Request) -> bool:
    """Return whether UI session authentication is currently active."""

    return bool(request.session.get("ui_authenticated"))


def _redirect_to_login() -> RedirectResponse:
    """Return local-login redirect response."""

    return RedirectResponse(url="/ui/login", status_code=status.HTTP_303_SEE_OTHER)


def _serialize_extraction(extraction: dict[str, Any] | None) -> str:
    """Serialize extraction payload for hidden-form propagation."""

    if extraction is None:
        return ""
    return json.dumps(extraction, separators=(",", ":"), sort_keys=True)


def _parse_extraction(raw_json: str | None) -> dict[str, Any] | None:
    """Parse extraction payload from hidden-form JSON."""

    if not raw_json:
        return None
    try:
        return StudentIntakeExtraction.model_validate_json(raw_json).model_dump(mode="json")
    except Exception:
        try:
            parsed = json.loads(raw_json)
        except json.JSONDecodeError:
            return None
        if isinstance(parsed, dict):
            return parsed
        return None


def _build_clarification_answers(form_data: dict[str, Any]) -> dict[str, Any]:
    """Extract clarification answers from request form payload."""

    answers: dict[str, Any] = {}
    for key, value in form_data.items():
        if not key.startswith("answer__"):
            continue
        field_key = key.removeprefix("answer__").strip()
        if not field_key:
            continue
        if value is None:
            continue
        text_value = str(value).strip()
        if not text_value:
            continue
        answers[field_key] = text_value
    return answers


def _status_label(status: IntakeSessionStatus) -> str:
    """Map DB intake status to local UI session list label."""

    if status == IntakeSessionStatus.NEEDS_CLARIFICATION:
        return "pending_questions"
    if status == IntakeSessionStatus.OPEN:
        return "validated"
    if status == IntakeSessionStatus.COMPLETED:
        return "committed"
    return "failed"


def _normalize_year_token(raw_token: str) -> str:
    """Normalize common academic-year token formats into YYYY-YYYY."""

    match = _ACADEMIC_YEAR_PATTERN.search(raw_token)
    if not match:
        return raw_token.upper()
    start_year = int(match.group("start"))
    end_token = match.group("end")
    if len(end_token) == 2:
        end_year = (start_year // 100) * 100 + int(end_token)
    else:
        end_year = int(end_token)
    if end_year < start_year:
        return raw_token.upper()
    return f"{start_year:04d}-{end_year:04d}"


def _get_conversation_id(request: Request) -> str:
    """Resolve or create stable UI conversation id for this browser session."""

    raw_value = request.session.get("ui_conversation_id")
    if isinstance(raw_value, str):
        conversation_id = get_or_create_conversation_id(raw_value)
    else:
        conversation_id = get_or_create_conversation_id(None)
    request.session["ui_conversation_id"] = conversation_id
    return conversation_id


def _get_chat_history(request: Request) -> list[dict[str, Any]]:
    """Return persisted UI chat history from session state."""

    conversation_id = _get_conversation_id(request)
    state = get_state(conversation_id)
    return [item for item in state.chat_history if isinstance(item, dict)]


def _save_chat_history(request: Request, history: list[dict[str, Any]]) -> None:
    """Persist server-side chat history with bounded size."""

    conversation_id = _get_conversation_id(request)
    state = get_state(conversation_id)
    state.chat_history = history[-_MAX_CHAT_MESSAGES:]


def _append_chat_message(
    request: Request,
    *,
    role: str,
    message_type: str,
    title: str,
    text: str,
    bullets: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Append one message to chat history and return updated list."""

    history = _get_chat_history(request)
    normalized_bullets = [
        str(item).strip()
        for item in (bullets or [])
        if str(item).strip()
    ]
    history.append(
        {
            "role": role,
            "type": message_type,
            "title": title,
            "text": text,
            "bullets": normalized_bullets,
        }
    )
    _save_chat_history(request, history)
    return history


def _set_active_session_id(request: Request, session_id: UUID | None) -> None:
    """Persist active intake session id for conversational follow-up prompts."""

    conversation_id = _get_conversation_id(request)
    state = get_state(conversation_id)
    if session_id is None:
        state.active_session_id = None
        return
    state.active_session_id = str(session_id)
    state.pre_session_state = None


def _get_active_session_id(request: Request) -> UUID | None:
    """Return active session id from UI session store if present."""

    conversation_id = _get_conversation_id(request)
    state = get_state(conversation_id)
    raw_value = state.active_session_id
    if not isinstance(raw_value, str) or not raw_value.strip():
        return None
    try:
        return UUID(raw_value)
    except ValueError:
        state.active_session_id = None
        return None


def _set_pre_session_state(
    request: Request,
    value: dict[str, Any] | None,
) -> None:
    """Persist pending pre-session clarification state for conversational continuity."""

    conversation_id = _get_conversation_id(request)
    state = get_state(conversation_id)
    state.pre_session_state = value


def _get_pre_session_state(request: Request) -> dict[str, Any] | None:
    """Return pending pre-session clarification state if currently active."""

    conversation_id = _get_conversation_id(request)
    state = get_state(conversation_id)
    raw_value = state.pre_session_state
    if not isinstance(raw_value, dict):
        return None
    return raw_value


def _remember_dashboard_snapshot(
    request: Request,
    *,
    prompt: str,
    extraction: dict[str, Any] | None,
    session_id: UUID | None,
    normalized_payload: dict[str, Any] | None,
    defaults_applied: dict[str, Any],
    applied_rule_codes: list[str],
    warnings: list[str],
    missing_fields: list[str],
    clarification_items: list[dict[str, Any]],
    commit_allowed: bool,
    write_plan: dict[str, Any] | None,
    tables_touched: list[str],
    commit_result: dict[str, Any] | None,
    ui_message: str | None,
    ui_error: str | None,
    ui_error_panel: dict[str, Any] | None,
    debug_trace: list[dict[str, Any]],
) -> None:
    """Persist latest dashboard state for conversational continuity on page reload."""

    conversation_id = _get_conversation_id(request)
    state = get_state(conversation_id)
    state.snapshot = {
        "prompt": prompt,
        "extraction": extraction,
        "session_id": str(session_id) if session_id else None,
        "normalized_payload": normalized_payload,
        "defaults_applied": defaults_applied,
        "applied_rule_codes": applied_rule_codes,
        "warnings": warnings,
        "missing_fields": missing_fields,
        "clarification_items": clarification_items,
        "commit_allowed": commit_allowed,
        "write_plan": write_plan,
        "tables_touched": tables_touched,
        "commit_result": commit_result,
        "ui_message": ui_message,
        "ui_error": ui_error,
        "ui_error_panel": ui_error_panel,
        "debug_trace": debug_trace,
    }


def _load_dashboard_snapshot(request: Request) -> dict[str, Any] | None:
    """Load previously persisted dashboard state."""

    conversation_id = _get_conversation_id(request)
    state = get_state(conversation_id)
    snapshot = state.snapshot
    if snapshot is None or not isinstance(snapshot, dict):
        return None
    return snapshot


def _clear_ui_conversation_state(request: Request) -> None:
    """Clear conversation messages, active session pointer, and cached snapshot."""

    conversation_id = _get_conversation_id(request)
    reset_state(conversation_id)


def _safe_serialize(value: Any) -> Any:
    """Return JSON-serializable values for debug panels and structured logs."""

    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _safe_serialize(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_safe_serialize(item) for item in value]
    return value


def _append_debug_event(
    debug_trace: list[dict[str, Any]],
    *,
    stage: str,
    session_id: UUID | None = None,
    payload: dict[str, Any] | None = None,
) -> None:
    """Append one debug-trace event entry for optional UI diagnostics output."""

    debug_trace.append(
        {
            "stage": stage,
            "session_id": str(session_id) if session_id else None,
            "payload": _safe_serialize(payload or {}),
        }
    )


def _log_stage(
    *,
    stage: str,
    session_id: UUID | None = None,
    payload: dict[str, Any] | None = None,
) -> None:
    """Emit a structured stage log line for diagnostics mode and traceability."""

    event = {
        "stage": stage,
        "session_id": str(session_id) if session_id else None,
        "payload": _safe_serialize(payload or {}),
    }
    logger.info("ui_flow %s", json.dumps(event, separators=(",", ":"), sort_keys=True, default=str))


def _build_ui_error_panel(
    *,
    message: str,
    stage: str,
    session_id: UUID | None,
    retry_safe: bool,
    business_tables_written: bool,
) -> dict[str, Any]:
    """Build structured friendly UI error payload shown on dashboard."""

    retry_text = "Yes, retry is safe." if retry_safe else "Retry may not be safe."
    write_text = (
        "Business-table writes may have occurred."
        if business_tables_written
        else "No business-table writes were performed."
    )
    suggestion = (
        "Resolve highlighted clarifications or input values, then regenerate preview."
        if retry_safe
        else "Review logs and session state before retrying this flow."
    )
    return {
        "title": "Review Flow Error",
        "message": message,
        "stage": stage,
        "session_id": str(session_id) if session_id else None,
        "business_writes": write_text,
        "retry_safe": retry_text,
        "next_action": suggestion,
    }


def _format_field_key(field_key: str) -> str:
    """Convert snake_case payload field names into readable chat labels."""

    words = field_key.replace("-", "_").split("_")
    return " ".join(word.capitalize() for word in words if word)


def _status_meta(
    *,
    session_id: UUID | None,
    commit_allowed: bool,
    clarification_items: list[dict[str, Any]],
    commit_result: dict[str, Any] | None,
    ui_error_panel: dict[str, Any] | None,
) -> dict[str, str]:
    """Compute human-facing UI status for top bar and side panel."""

    if ui_error_panel is not None and ui_error_panel.get("stage", "").startswith("ui.commit"):
        return {"label": "Failed", "code": "failed", "tone": "danger"}
    if commit_result is not None and commit_result.get("committed"):
        return {"label": "Committed", "code": "committed", "tone": "good"}
    if session_id is None:
        return {"label": "Preview", "code": "preview", "tone": "neutral"}
    if commit_allowed and not clarification_items:
        return {"label": "Ready To Commit", "code": "ready", "tone": "good"}
    if clarification_items:
        return {"label": "Needs Clarification", "code": "needs_clarification", "tone": "warn"}
    return {"label": "Preview", "code": "preview", "tone": "neutral"}


def _group_table_plans(write_plan: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Group table write plans into reviewer-friendly sections."""

    if not write_plan:
        return []

    table_plans = write_plan.get("table_plans")
    if not isinstance(table_plans, list):
        return []

    label_map = {
        "students": "Student",
        "enrollments": "Enrollment",
        "enrollment_subjects": "Subject Assignments",
        "intake_sessions": "Session / Audit",
        "clarification_items": "Session / Audit",
    }

    grouped: dict[str, list[dict[str, Any]]] = {}
    for item in table_plans:
        if not isinstance(item, dict):
            continue
        table_name = str(item.get("table_name", "other"))
        group_name = label_map.get(table_name, "Other")
        grouped.setdefault(group_name, []).append(item)

    ordered_names = ["Student", "Enrollment", "Subject Assignments", "Session / Audit", "Other"]
    grouped_cards: list[dict[str, Any]] = []
    for name in ordered_names:
        plans = grouped.get(name)
        if not plans:
            continue
        grouped_cards.append({"name": name, "plans": plans})
    return grouped_cards


def _build_chat_messages(
    *,
    prompt: str,
    extraction: dict[str, Any] | None,
    normalized_payload: dict[str, Any] | None,
    defaults_applied: dict[str, Any],
    applied_rule_codes: list[str],
    warnings: list[str],
    missing_fields: list[str],
    clarification_items: list[dict[str, Any]],
    commit_allowed: bool,
    commit_result: dict[str, Any] | None,
    ui_message: str | None,
    ui_error_panel: dict[str, Any] | None,
    tables_touched: list[str],
) -> list[dict[str, Any]]:
    """Build chat-style message thread for the review dashboard."""

    messages: list[dict[str, Any]] = []

    if prompt:
        messages.append(
            {
                "type": "user_prompt",
                "role": "user",
                "title": "You",
                "text": prompt,
                "bullets": [],
            }
        )

    if extraction:
        extracted_bits: list[str] = []
        for key in ("student_name", "grade", "academic_year_code", "stream_code", "writing_instrument"):
            value = extraction.get(key)
            if value is None or value == "":
                continue
            extracted_bits.append(f"{_format_field_key(key)}: {value}")
        elective_values = extraction.get("elective_choices")
        if isinstance(elective_values, list) and elective_values:
            extracted_bits.append(f"Elective Choices: {', '.join(str(v) for v in elective_values)}")

        messages.append(
            {
                "type": "assistant_interpretation",
                "role": "assistant",
                "title": "Assistant",
                "text": "Here is what I understood from your prompt.",
                "bullets": extracted_bits,
            }
        )

    if normalized_payload:
        normalized_bits: list[str] = []
        for key in ("student_name", "grade", "academic_year_code", "stream_code", "writing_instrument"):
            value = normalized_payload.get(key)
            if value is None or value == "":
                continue
            normalized_bits.append(f"Normalized {_format_field_key(key)}: {value}")
        elective_values = normalized_payload.get("elective_choices")
        if isinstance(elective_values, list) and elective_values:
            normalized_bits.append(f"Normalized Elective Choices: {', '.join(str(v) for v in elective_values)}")

        messages.append(
            {
                "type": "assistant_interpretation",
                "role": "assistant",
                "title": "Assistant",
                "text": "I normalized the intake payload using deterministic service rules.",
                "bullets": normalized_bits,
            }
        )

    if defaults_applied:
        default_bits = [f"{_format_field_key(key)}: {value}" for key, value in defaults_applied.items()]
        messages.append(
            {
                "type": "system_status",
                "role": "assistant",
                "title": "System",
                "text": "Policy defaults were applied where explicitly allowed.",
                "bullets": default_bits,
            }
        )

    if applied_rule_codes:
        messages.append(
            {
                "type": "system_status",
                "role": "assistant",
                "title": "System",
                "text": "Deterministic rules were evaluated for this intake.",
                "bullets": applied_rule_codes,
            }
        )

    if warnings:
        messages.append(
            {
                "type": "assistant_warning",
                "role": "assistant",
                "title": "Assistant",
                "text": "I found warning conditions during review.",
                "bullets": warnings,
            }
        )

    if missing_fields or clarification_items:
        missing = [f"{_format_field_key(field)} is required." for field in missing_fields]
        clarification_summary = [
            str(item.get("question_text"))
            for item in clarification_items
            if item.get("question_text")
        ]
        dependent_notes: list[str] = []
        if (
            normalized_payload is not None
            and isinstance(normalized_payload.get("grade"), int)
            and int(normalized_payload["grade"]) in {11, 12}
            and "stream_code" in missing_fields
        ):
            dependent_notes.append(
                "Stream is required first. Elective options for grade 11/12 are derived only after stream selection."
            )
        messages.append(
            {
                "type": "assistant_clarification",
                "role": "assistant",
                "title": "Assistant",
                "text": "I need clarification before commit can continue.",
                "bullets": [*missing, *clarification_summary, *dependent_notes],
            }
        )

    if normalized_payload:
        preview_text = (
            "The preview is ready. No business-table writes have been made yet."
            if commit_allowed and not clarification_items
            else "Preview is available, but commit remains blocked until required clarifications are resolved."
        )
        messages.append(
            {
                "type": "assistant_preview_ready",
                "role": "assistant",
                "title": "Assistant",
                "text": preview_text,
                "bullets": [f"Tables in preview scope: {', '.join(tables_touched) if tables_touched else 'none'}"],
            }
        )

    if ui_message:
        messages.append(
            {
                "type": "system_status",
                "role": "assistant",
                "title": "System",
                "text": ui_message,
                "bullets": [],
            }
        )

    if ui_error_panel:
        error_type = (
            "assistant_commit_failure"
            if str(ui_error_panel.get("stage", "")).startswith("ui.commit")
            else "system_status"
        )
        messages.append(
            {
                "type": error_type,
                "role": "assistant",
                "title": "System",
                "text": ui_error_panel.get("message", "A review error occurred."),
                "bullets": [
                    f"Failed step: {ui_error_panel.get('stage', 'unknown')}",
                    str(ui_error_panel.get("business_writes", "")),
                    str(ui_error_panel.get("retry_safe", "")),
                    str(ui_error_panel.get("next_action", "")),
                ],
            }
        )

    if commit_result:
        if commit_result.get("committed"):
            summary_bits = [
                f"Student ID: {commit_result.get('student_id')}",
                f"Enrollment ID: {commit_result.get('enrollment_id')}",
                f"Subject IDs: {', '.join(str(item) for item in commit_result.get('subject_ids', []))}",
            ]
            messages.append(
                {
                    "type": "assistant_commit_success",
                    "role": "assistant",
                    "title": "Assistant",
                    "text": "Commit completed successfully. Student, enrollment, and subject updates were written in one transaction.",
                    "bullets": summary_bits,
                }
            )
        else:
            messages.append(
                {
                    "type": "assistant_commit_failure",
                    "role": "assistant",
                    "title": "Assistant",
                    "text": "I am blocked from committing until required clarifications are resolved.",
                    "bullets": [str(item) for item in commit_result.get("warnings", [])],
                }
            )

    return messages


def _find_allowed_option(prompt: str, allowed_options: list[str]) -> str | None:
    """Return allowed option matched from prompt text, if any."""

    lowered_prompt = prompt.lower()
    for option in allowed_options:
        normalized = str(option).strip()
        if not normalized:
            continue
        if normalized.lower() in lowered_prompt:
            return normalized
    return None


def _derive_answers_from_prompt(
    *,
    prompt: str,
    clarification_items: list[dict[str, Any]],
) -> dict[str, Any]:
    """Infer clarification answers from a follow-up conversational prompt."""

    answers: dict[str, Any] = {}
    lowered_prompt = prompt.lower()

    for item in clarification_items:
        field_key = str(item.get("field_key", "")).strip()
        if not field_key:
            continue

        allowed_raw = item.get("allowed_options")
        allowed_options: list[str] = []
        if isinstance(allowed_raw, list):
            allowed_options = [str(value) for value in allowed_raw if str(value).strip()]

        matched_option = _find_allowed_option(prompt, allowed_options)
        if matched_option is not None:
            answers[field_key] = matched_option
            continue

        if field_key == "writing_instrument":
            if "pen" in lowered_prompt:
                answers[field_key] = "pen"
                continue
            if "pencil" in lowered_prompt:
                answers[field_key] = "pencil"
                continue

        if field_key == "grade":
            grade_match = re.search(r"\b(?:class|grade)\s*(1[0-2]|[1-9])\b", lowered_prompt)
            if grade_match:
                answers[field_key] = int(grade_match.group(1))
                continue
            standalone = re.search(r"\b(1[0-2]|[1-9])\b", lowered_prompt)
            if standalone:
                answers[field_key] = int(standalone.group(1))
                continue

        if field_key == "academic_year_code":
            year_match = _ACADEMIC_YEAR_PATTERN.search(prompt)
            if year_match:
                answers[field_key] = _normalize_year_token(year_match.group(0))
                continue

    return answers


def _derive_answers_from_extraction(
    *,
    prompt: str,
    extraction: StudentIntakeExtraction | None,
) -> dict[str, Any]:
    """Map follow-up extraction values to safe session updates when explicitly mentioned."""

    if extraction is None:
        return {}

    answers: dict[str, Any] = {}
    lowered_prompt = prompt.lower()

    has_grade_mention = bool(
        re.search(r"\b(?:class|grade)\b", lowered_prompt)
        or re.search(r"\b(1[0-2]|[1-9])(st|nd|rd|th)\b", lowered_prompt)
    )
    has_year_mention = bool(_ACADEMIC_YEAR_PATTERN.search(prompt))
    has_stream_mention = any(
        token in lowered_prompt
        for token in ("stream", "pcm", "pcmb", "commerce", "humanities", "science", "arts")
    )
    has_writing_mention = "pen" in lowered_prompt or "pencil" in lowered_prompt
    has_elective_mention = any(
        token in lowered_prompt for token in ("elective", "subject", "choose", "select", "option")
    )
    has_student_mention = any(
        token in lowered_prompt for token in ("student", "name", "for ")
    )

    if extraction.grade is not None and has_grade_mention:
        answers["grade"] = extraction.grade

    if extraction.academic_year_code and has_year_mention:
        answers["academic_year_code"] = _normalize_year_token(extraction.academic_year_code)

    if extraction.stream_code and has_stream_mention:
        answers["stream_code"] = str(extraction.stream_code).upper()

    if extraction.writing_instrument and has_writing_mention:
        answers["writing_instrument"] = str(extraction.writing_instrument).lower()

    if extraction.elective_choices and has_elective_mention:
        answers["elective_choices"] = [
            str(value).strip().upper()
            for value in extraction.elective_choices
            if str(value).strip()
        ]

    if extraction.student_name and has_student_mention and len(extraction.student_name.strip()) >= 2:
        answers["student_name"] = extraction.student_name.strip()

    return answers


def _derive_answers_from_plain_prompt(prompt: str) -> dict[str, Any]:
    """Derive minimal structured updates from follow-up text without LLM extraction."""

    answers: dict[str, Any] = {}
    lowered_prompt = prompt.lower()

    grade_match = re.search(r"\b(?:class|grade)\s*(1[0-2]|[1-9])\b", lowered_prompt)
    if grade_match:
        answers["grade"] = int(grade_match.group(1))
    else:
        ordinal_grade_match = re.search(
            r"\b(1[0-2]|[1-9])(?:st|nd|rd|th)\s*(?:class|grade)?\b",
            lowered_prompt,
        )
        if ordinal_grade_match:
            answers["grade"] = int(ordinal_grade_match.group(1))

    if "without stream" in lowered_prompt or "no stream" in lowered_prompt:
        answers["stream_code"] = None
    elif "pcmb" in lowered_prompt:
        answers["stream_code"] = "PCMB"
    elif "pcm" in lowered_prompt:
        answers["stream_code"] = "PCM"
    elif "commerce" in lowered_prompt:
        answers["stream_code"] = "COMMERCE"
    elif "humanities" in lowered_prompt or "arts" in lowered_prompt:
        answers["stream_code"] = "HUMANITIES"
    elif "science" in lowered_prompt and "stream" in lowered_prompt:
        answers["stream_code"] = "SCIENCE"

    year_match = _ACADEMIC_YEAR_PATTERN.search(prompt)
    if year_match:
        answers["academic_year_code"] = _normalize_year_token(year_match.group(0))

    if "pen" in lowered_prompt:
        answers["writing_instrument"] = "pen"
    elif "pencil" in lowered_prompt:
        answers["writing_instrument"] = "pencil"

    elective_tokens = {
        "french": "FRENCH",
        "sanskrit": "SANSKRIT",
        "biology": "BIOLOGY",
        "chemistry": "CHEMISTRY",
        "computer science": "COMPUTER_SCIENCE",
        "computer_science": "COMPUTER_SCIENCE",
    }
    parsed_electives: list[str] = []
    for token, canonical in elective_tokens.items():
        if token in lowered_prompt:
            parsed_electives.append(canonical)
    if parsed_electives:
        answers["elective_choices"] = sorted(set(parsed_electives))

    name_match = re.search(r"\bfor\s+([a-z][a-z\-']+)\b", lowered_prompt)
    if not name_match:
        name_match = re.search(r"\b([a-z][a-z\-']+)\s+is\s+in\s+class\b", lowered_prompt)
    if name_match:
        candidate = name_match.group(1).strip()
        if candidate not in {"student", "class", "grade", "stream"}:
            answers["student_name"] = candidate.capitalize()

    return answers


def _is_summary_request(prompt: str) -> bool:
    """Return whether prompt is asking for current plan summary instead of field updates."""

    lowered = prompt.lower()
    summary_tokens = (
        "summary",
        "summarize",
        "what are you adding",
        "what data",
        "what will change",
        "show changes",
        "recap",
    )
    return any(token in lowered for token in summary_tokens)


def _build_preview_summary_bullets(preview: IntakePreviewResponse) -> list[str]:
    """Build concise conversational summary bullets from deterministic preview model."""

    payload = preview.normalized_payload
    bullets = [
        f"Student: {payload.student_name}",
        f"Grade: {payload.grade}",
        f"Academic Year: {payload.academic_year_code}",
    ]
    if payload.stream_code:
        bullets.append(f"Stream: {payload.stream_code}")
    if payload.writing_instrument:
        bullets.append(f"Writing Instrument: {payload.writing_instrument}")
    if payload.elective_choices:
        bullets.append(
            "Elective Choices: " + ", ".join(str(item) for item in payload.elective_choices)
        )

    if preview.clarification_items:
        bullets.append(
            "Pending Clarifications: "
            + ", ".join(item.field_key for item in preview.clarification_items)
        )
    else:
        bullets.append("No pending clarifications.")

    bullets.append(
        "Commit Eligibility: "
        + ("ready for approval and commit" if preview.commit_allowed else "blocked")
    )
    return bullets


def _normalize_optional_text(value: Any) -> str | None:
    """Normalize optional text value into stripped string or None."""

    if value is None:
        return None
    text_value = str(value).strip()
    return text_value or None


def _coerce_grade(value: Any) -> int | None:
    """Coerce grade-like value into integer 1..12 or None if invalid."""

    if value is None:
        return None
    try:
        numeric = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    if 1 <= numeric <= 12:
        return numeric
    return None


def _coerce_elective_choices(value: Any) -> list[str]:
    """Normalize elective choices into uppercase list values."""

    if value is None:
        return []
    if isinstance(value, list):
        return [str(item).strip().upper() for item in value if str(item).strip()]

    text_value = str(value).strip()
    if not text_value:
        return []
    if "," in text_value:
        return [item.strip().upper() for item in text_value.split(",") if item.strip()]
    return [text_value.upper()]


def _materialize_payload_from_partial_extraction(
    *,
    workflow_service: IntakeWorkflowService,
    session: Session,
    partial_extraction: dict[str, Any],
) -> tuple[
    StudentIntakePayload | None,
    dict[str, Any],
    list[dict[str, Any]],
    list[str],
]:
    """Build structured payload from partial extraction + deterministic defaults."""

    warnings: list[str] = []
    normalized_extraction = dict(partial_extraction)

    student_name = _normalize_optional_text(normalized_extraction.get("student_name"))
    normalized_extraction["student_name"] = student_name
    if student_name and " " not in student_name:
        warnings.append(
            "Only one name token was provided. You can provide full name if available."
        )

    grade = _coerce_grade(normalized_extraction.get("grade"))
    if normalized_extraction.get("grade") is not None and grade is None:
        warnings.append("Grade value was invalid and must be clarified.")
    normalized_extraction["grade"] = grade

    academic_year_code = _normalize_optional_text(normalized_extraction.get("academic_year_code"))
    if not academic_year_code:
        default_year = workflow_service.resolve_default_academic_year_code(session)
        if default_year:
            academic_year_code = default_year
            warnings.append(
                f"Defaulted academic_year_code to active year '{default_year}'."
            )
    normalized_extraction["academic_year_code"] = academic_year_code

    writing_instrument = _normalize_optional_text(normalized_extraction.get("writing_instrument"))
    if writing_instrument:
        writing_instrument = writing_instrument.lower()
    normalized_extraction["writing_instrument"] = writing_instrument

    stream_code = _normalize_optional_text(normalized_extraction.get("stream_code"))
    if stream_code:
        stream_code = stream_code.upper()
    normalized_extraction["stream_code"] = stream_code

    elective_choices = _coerce_elective_choices(normalized_extraction.get("elective_choices"))
    normalized_extraction["elective_choices"] = elective_choices

    clarification_items: list[dict[str, Any]] = []
    if not student_name:
        clarification_items.append(
            {
                "field_key": "student_name",
                "question_text": "What is the student's full name?",
                "allowed_options": [],
                "default_value": None,
            }
        )
    if grade is None:
        clarification_items.append(
            {
                "field_key": "grade",
                "question_text": "What is the student's grade/class (1-12)?",
                "allowed_options": [str(value) for value in range(1, 13)],
                "default_value": None,
            }
        )
    if not academic_year_code:
        available_years = workflow_service.list_active_academic_year_codes(session)
        clarification_items.append(
            {
                "field_key": "academic_year_code",
                "question_text": "Which academic year should be used for this intake?",
                "allowed_options": available_years,
                "default_value": available_years[0] if len(available_years) == 1 else None,
            }
        )

    if clarification_items:
        return None, normalized_extraction, clarification_items, warnings

    assert student_name is not None
    assert grade is not None
    assert academic_year_code is not None
    payload = StudentIntakePayload(
        student_name=student_name,
        grade=grade,
        academic_year_code=academic_year_code,
        writing_instrument=writing_instrument,
        stream_code=stream_code,
        elective_choices=elective_choices,
    )
    return payload, normalized_extraction, [], warnings


def _base_dashboard_context(request: Request) -> dict[str, Any]:
    """Return baseline template context for dashboard page."""

    settings = get_settings()
    return {
        "request": request,
        "page_title": "Local Review Chat",
        "prompt": "",
        "composer_prompt": "",
        "session_id": None,
        "extraction": None,
        "normalized_payload": None,
        "defaults_applied": {},
        "applied_rule_codes": [],
        "warnings": [],
        "missing_fields": [],
        "clarification_items": [],
        "commit_allowed": False,
        "write_plan": None,
        "commit_result": None,
        "tables_touched": [],
        "ui_message": None,
        "ui_error": None,
        "ui_error_panel": None,
        "extraction_json": "",
        "debug_enabled": settings.debug_ui,
        "debug_trace": [],
        "status_label": "Preview",
        "status_code": "preview",
        "status_tone": "neutral",
        "chat_messages": _get_chat_history(request),
        "grouped_table_plans": [],
        "commit_ready": False,
    }


def _render_dashboard(
    request: Request,
    *,
    prompt: str,
    extraction: dict[str, Any] | None,
    session_id: UUID | None,
    normalized_payload: dict[str, Any] | None,
    defaults_applied: dict[str, Any],
    applied_rule_codes: list[str],
    warnings: list[str],
    missing_fields: list[str],
    clarification_items: list[dict[str, Any]],
    commit_allowed: bool,
    write_plan: dict[str, Any] | None,
    tables_touched: list[str] | None = None,
    commit_result: dict[str, Any] | None = None,
    ui_message: str | None = None,
    ui_error: str | None = None,
    ui_error_panel: dict[str, Any] | None = None,
    debug_trace: list[dict[str, Any]] | None = None,
    chat_messages: list[dict[str, Any]] | None = None,
) -> HTMLResponse:
    """Render dashboard template with hydrated workflow state."""

    status = _status_meta(
        session_id=session_id,
        commit_allowed=commit_allowed,
        clarification_items=clarification_items,
        commit_result=commit_result,
        ui_error_panel=ui_error_panel,
    )
    grouped_table_plans = _group_table_plans(write_plan)
    commit_ready = bool(session_id and commit_allowed and not clarification_items)
    effective_tables_touched = tables_touched or []
    effective_debug_trace = debug_trace or []
    effective_chat_messages = chat_messages if chat_messages is not None else _get_chat_history(request)
    if not effective_chat_messages:
        effective_chat_messages = _build_chat_messages(
            prompt=prompt,
            extraction=extraction,
            normalized_payload=normalized_payload,
            defaults_applied=defaults_applied,
            applied_rule_codes=applied_rule_codes,
            warnings=warnings,
            missing_fields=missing_fields,
            clarification_items=clarification_items,
            commit_allowed=commit_allowed,
            commit_result=commit_result,
            ui_message=ui_message,
            ui_error_panel=ui_error_panel,
            tables_touched=effective_tables_touched,
        )
        _save_chat_history(request, effective_chat_messages)

    context = _base_dashboard_context(request)
    context.update(
        {
            "prompt": prompt,
            "composer_prompt": "",
            "session_id": str(session_id) if session_id else None,
            "extraction": extraction,
            "normalized_payload": normalized_payload,
            "defaults_applied": defaults_applied,
            "applied_rule_codes": applied_rule_codes,
            "warnings": warnings,
            "missing_fields": missing_fields,
            "clarification_items": clarification_items,
            "commit_allowed": commit_allowed,
            "write_plan": write_plan,
            "tables_touched": effective_tables_touched,
            "commit_result": commit_result,
            "ui_message": ui_message,
            "ui_error": ui_error,
            "ui_error_panel": ui_error_panel,
            "extraction_json": _serialize_extraction(extraction),
            "debug_trace": effective_debug_trace,
            "status_label": status["label"],
            "status_code": status["code"],
            "status_tone": status["tone"],
            "chat_messages": effective_chat_messages,
            "grouped_table_plans": grouped_table_plans,
            "commit_ready": commit_ready,
        }
    )
    _remember_dashboard_snapshot(
        request,
        prompt=prompt,
        extraction=extraction,
        session_id=session_id,
        normalized_payload=normalized_payload,
        defaults_applied=defaults_applied,
        applied_rule_codes=applied_rule_codes,
        warnings=warnings,
        missing_fields=missing_fields,
        clarification_items=clarification_items,
        commit_allowed=commit_allowed,
        write_plan=write_plan,
        tables_touched=effective_tables_touched,
        commit_result=commit_result,
        ui_message=ui_message,
        ui_error=ui_error,
        ui_error_panel=ui_error_panel,
        debug_trace=effective_debug_trace,
    )
    if commit_result and bool(commit_result.get("committed")):
        _set_active_session_id(request, None)
    else:
        _set_active_session_id(request, session_id)
    response = templates.TemplateResponse(
        request=request,
        name="ui/dashboard.html",
        context=context,
    )
    response.headers["Cache-Control"] = "no-store"
    return response


def _render_dashboard_error(
    request: Request,
    *,
    prompt: str,
    extraction: dict[str, Any] | None,
    session_id: UUID | None,
    normalized_payload: dict[str, Any] | None,
    defaults_applied: dict[str, Any],
    applied_rule_codes: list[str],
    warnings: list[str],
    missing_fields: list[str],
    clarification_items: list[dict[str, Any]],
    commit_allowed: bool,
    write_plan: dict[str, Any] | None,
    tables_touched: list[str] | None,
    exception: Exception,
    fallback_message: str,
    fallback_stage: str,
    debug_trace: list[dict[str, Any]],
) -> HTMLResponse:
    """Render a friendly dashboard error state and structured diagnostics trace."""

    if isinstance(exception, WorkflowServiceError):
        stage = exception.stage
        message = str(exception)
        retry_safe = exception.retry_safe
        business_writes = exception.business_tables_written
        error_session_id = exception.session_id or session_id
    elif isinstance(exception, IntakeSessionNotFoundError):
        stage = fallback_stage
        message = str(exception)
        retry_safe = True
        business_writes = False
        error_session_id = session_id
    else:
        stage = fallback_stage
        message = fallback_message
        retry_safe = True
        business_writes = False
        error_session_id = session_id

    error_panel = _build_ui_error_panel(
        message=message,
        stage=stage,
        session_id=error_session_id,
        retry_safe=retry_safe,
        business_tables_written=business_writes,
    )
    _append_debug_event(
        debug_trace,
        stage="ui.error",
        session_id=error_session_id,
        payload={"error_type": type(exception).__name__, "message": str(exception), "stage": stage},
    )
    logger.exception(
        "ui_flow_error %s",
        json.dumps(
            {
                "stage": stage,
                "session_id": str(error_session_id) if error_session_id else None,
                "error_type": type(exception).__name__,
                "message": str(exception),
            },
            separators=(",", ":"),
            sort_keys=True,
        ),
    )

    history = _append_chat_message(
        request,
        role="assistant",
        message_type="system_status",
        title="System",
        text=message,
        bullets=[
            f"Failed step: {stage}",
            error_panel["business_writes"],
            error_panel["retry_safe"],
            error_panel["next_action"],
        ],
    )

    return _render_dashboard(
        request,
        prompt=prompt,
        extraction=extraction,
        session_id=session_id,
        normalized_payload=normalized_payload,
        defaults_applied=defaults_applied,
        applied_rule_codes=applied_rule_codes,
        warnings=warnings,
        missing_fields=missing_fields,
        clarification_items=clarification_items,
        commit_allowed=commit_allowed,
        write_plan=write_plan,
        tables_touched=tables_touched,
        ui_error=message,
        ui_error_panel=error_panel,
        debug_trace=debug_trace,
        chat_messages=history,
    )


@router.get("/login", response_class=HTMLResponse)
def ui_login_page(request: Request) -> Response:
    """Render local UI login page."""

    if _is_authenticated(request):
        return RedirectResponse(url="/ui", status_code=status.HTTP_303_SEE_OTHER)

    response = templates.TemplateResponse(
        request=request,
        name="ui/login.html",
        context={"request": request, "error": None},
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/login", response_class=HTMLResponse)
async def ui_login_submit(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> Response:
    """Validate local UI credentials and establish session cookie."""

    form = await request.form()
    username = str(form.get("username", "")).strip()
    password = str(form.get("password", "")).strip()

    if (
        username == settings.local_ui_username
        and password == settings.local_ui_password
    ):
        request.session["ui_authenticated"] = True
        request.session["ui_username"] = username
        _clear_ui_conversation_state(request)
        return RedirectResponse(url="/ui", status_code=status.HTTP_303_SEE_OTHER)

    response = templates.TemplateResponse(
        request=request,
        name="ui/login.html",
        context={"request": request, "error": "Invalid username or password."},
        status_code=status.HTTP_401_UNAUTHORIZED,
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/logout")
def ui_logout(request: Request) -> Response:
    """Clear UI session and redirect to login."""

    raw_conversation_id = request.session.get("ui_conversation_id")
    if isinstance(raw_conversation_id, str):
        reset_state(raw_conversation_id)
    request.session.clear()
    return RedirectResponse(url="/ui/login", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/logout")
def ui_logout_post(request: Request) -> Response:
    """POST alias for logout action."""

    raw_conversation_id = request.session.get("ui_conversation_id")
    if isinstance(raw_conversation_id, str):
        reset_state(raw_conversation_id)
    request.session.clear()
    return RedirectResponse(url="/ui/login", status_code=status.HTTP_303_SEE_OTHER)


@router.get("", response_class=HTMLResponse)
def ui_dashboard(request: Request) -> Response:
    """Render initial local review dashboard."""

    if not _is_authenticated(request):
        return _redirect_to_login()

    snapshot = _load_dashboard_snapshot(request)
    if snapshot is None:
        response = templates.TemplateResponse(
            request=request,
            name="ui/dashboard.html",
            context=_base_dashboard_context(request),
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    session_id: UUID | None = None
    raw_session_id = snapshot.get("session_id")
    if isinstance(raw_session_id, str) and raw_session_id:
        try:
            session_id = UUID(raw_session_id)
        except ValueError:
            session_id = None

    return _render_dashboard(
        request,
        prompt=str(snapshot.get("prompt", "")),
        extraction=snapshot.get("extraction") if isinstance(snapshot.get("extraction"), dict) else None,
        session_id=session_id,
        normalized_payload=(
            snapshot.get("normalized_payload")
            if isinstance(snapshot.get("normalized_payload"), dict)
            else None
        ),
        defaults_applied=(
            snapshot.get("defaults_applied")
            if isinstance(snapshot.get("defaults_applied"), dict)
            else {}
        ),
        applied_rule_codes=(
            snapshot.get("applied_rule_codes")
            if isinstance(snapshot.get("applied_rule_codes"), list)
            else []
        ),
        warnings=(
            snapshot.get("warnings")
            if isinstance(snapshot.get("warnings"), list)
            else []
        ),
        missing_fields=(
            snapshot.get("missing_fields")
            if isinstance(snapshot.get("missing_fields"), list)
            else []
        ),
        clarification_items=(
            snapshot.get("clarification_items")
            if isinstance(snapshot.get("clarification_items"), list)
            else []
        ),
        commit_allowed=bool(snapshot.get("commit_allowed", False)),
        write_plan=snapshot.get("write_plan") if isinstance(snapshot.get("write_plan"), dict) else None,
        tables_touched=(
            snapshot.get("tables_touched")
            if isinstance(snapshot.get("tables_touched"), list)
            else []
        ),
        commit_result=(
            snapshot.get("commit_result")
            if isinstance(snapshot.get("commit_result"), dict)
            else None
        ),
        ui_message=str(snapshot.get("ui_message")) if snapshot.get("ui_message") else None,
        ui_error=str(snapshot.get("ui_error")) if snapshot.get("ui_error") else None,
        ui_error_panel=(
            snapshot.get("ui_error_panel")
            if isinstance(snapshot.get("ui_error_panel"), dict)
            else None
        ),
        debug_trace=(
            snapshot.get("debug_trace")
            if isinstance(snapshot.get("debug_trace"), list)
            else []
        ),
        chat_messages=_get_chat_history(request),
    )


@router.get("/new-session")
def ui_new_session(request: Request) -> Response:
    """Start a fresh conversational review thread."""

    if not _is_authenticated(request):
        return _redirect_to_login()

    _clear_ui_conversation_state(request)
    return RedirectResponse(url="/ui", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/analyze", response_class=HTMLResponse)
async def ui_analyze_prompt(
    request: Request,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    """Analyze natural-language prompt without committing business tables."""

    if not _is_authenticated(request):
        return _redirect_to_login()

    debug_trace: list[dict[str, Any]] = []
    form = await request.form()
    form_payload = {key: value for key, value in form.multi_items()}
    prompt = str(form_payload.get("prompt", "")).strip()
    direct_answers = _build_clarification_answers(form_payload)
    _append_debug_event(
        debug_trace,
        stage="ui.analyze.request",
        payload={"prompt": prompt, "direct_answers": direct_answers},
    )
    _log_stage(stage="ui.analyze.request", payload={"prompt": prompt, "direct_answers": direct_answers})

    if not prompt and not direct_answers:
        history = _append_chat_message(
            request,
            role="assistant",
            message_type="system_status",
            title="System",
            text="Prompt is required before analysis.",
        )
        return _render_dashboard(
            request,
            prompt="",
            extraction=None,
            session_id=None,
            normalized_payload=None,
            defaults_applied={},
            applied_rule_codes=[],
            warnings=[],
            missing_fields=[],
            clarification_items=[],
            commit_allowed=False,
            write_plan=None,
            ui_error="Prompt is required before analysis.",
            ui_error_panel=_build_ui_error_panel(
                message="Prompt is required before analysis.",
                stage="ui.analyze.request",
                session_id=None,
                retry_safe=True,
                business_tables_written=False,
            ),
            debug_trace=debug_trace,
            chat_messages=history,
        )

    if prompt:
        history = _append_chat_message(
            request,
            role="user",
            message_type="user_prompt",
            title="You",
            text=prompt,
        )
    else:
        history = _get_chat_history(request)

    if direct_answers:
        history = _append_chat_message(
            request,
            role="user",
            message_type="user_prompt",
            title="You",
            text="Applied clarification answers.",
            bullets=[
                f"{_format_field_key(key)}: {value}"
                for key, value in direct_answers.items()
            ],
        )

    workflow_service = IntakeWorkflowService()
    orchestrator = _build_orchestrator()
    active_session_id = _get_active_session_id(request)
    if active_session_id is not None:
        try:
            active_preview = workflow_service.preview(
                session,
                IntakePreviewRequest(session_id=active_session_id),
            )
            clarification_payload = [
                item.model_dump(mode="json")
                for item in active_preview.clarification_items
            ]
            inferred_answers = _derive_answers_from_prompt(
                prompt=prompt,
                clarification_items=clarification_payload,
            )
            extraction_answers: dict[str, Any] = {}
            extracted_follow_up: StudentIntakeExtraction | None = None
            try:
                extracted_follow_up = await _extract_follow_up_with_timeout(
                    orchestrator=orchestrator,
                    prompt=prompt,
                    timeout_seconds=settings.ui_orchestration_timeout_seconds,
                )
                extraction_answers = _derive_answers_from_extraction(
                    prompt=prompt,
                    extraction=extracted_follow_up,
                )
            except Exception:
                extraction_answers = {}

            fallback_answers = _derive_answers_from_plain_prompt(prompt)
            merged_answers = dict(fallback_answers)
            merged_answers.update(extraction_answers)
            merged_answers.update(inferred_answers)
            merged_answers.update(direct_answers)

            if not merged_answers and _is_summary_request(prompt):
                history = _append_chat_message(
                    request,
                    role="assistant",
                    message_type="assistant_preview_ready",
                    title="Assistant",
                    text="Here is the current review summary from deterministic preview.",
                    bullets=_build_preview_summary_bullets(active_preview),
                )
                return _render_dashboard(
                    request,
                    prompt=prompt,
                    extraction=(
                        extracted_follow_up.model_dump(mode="json")
                        if extracted_follow_up is not None
                        else None
                    ),
                    session_id=active_session_id,
                    normalized_payload=active_preview.normalized_payload.model_dump(mode="json"),
                    defaults_applied=active_preview.defaults_applied,
                    applied_rule_codes=active_preview.applied_rule_codes,
                    warnings=active_preview.warnings,
                    missing_fields=active_preview.missing_fields,
                    clarification_items=clarification_payload,
                    commit_allowed=active_preview.commit_allowed,
                    write_plan=active_preview.model_dump(mode="json"),
                    tables_touched=active_preview.tables_touched,
                    ui_message="Summary generated from active session preview.",
                    debug_trace=debug_trace,
                    chat_messages=history,
                )

            if merged_answers:
                workflow_service.clarify(
                    session,
                    IntakeClarifyRequest(
                        session_id=active_session_id,
                        answers=merged_answers,
                    ),
                )
                preview = workflow_service.preview(
                    session,
                    IntakePreviewRequest(session_id=active_session_id),
                )
                history = _append_chat_message(
                    request,
                    role="assistant",
                    message_type="assistant_interpretation",
                    title="Assistant",
                    text="I applied your follow-up message to the active clarification flow and regenerated preview.",
                    bullets=[
                        f"{_format_field_key(key)}: {value}"
                        for key, value in merged_answers.items()
                    ],
                )
                if preview.commit_allowed and not preview.clarification_items:
                    history = _append_chat_message(
                        request,
                        role="assistant",
                        message_type="assistant_preview_ready",
                        title="Assistant",
                        text="The session is now ready for approval and commit.",
                        bullets=[
                            "No business-table writes have been made yet.",
                            "Review the side panel and approve when ready.",
                        ],
                    )
                else:
                    history = _append_chat_message(
                        request,
                        role="assistant",
                        message_type="assistant_clarification",
                        title="Assistant",
                        text="I still need more details before commit can proceed.",
                        bullets=[item.question_text for item in preview.clarification_items],
                    )
                return _render_dashboard(
                    request,
                    prompt=prompt,
                    extraction=(
                        extracted_follow_up.model_dump(mode="json")
                        if extracted_follow_up is not None
                        else None
                    ),
                    session_id=active_session_id,
                    normalized_payload=preview.normalized_payload.model_dump(mode="json"),
                    defaults_applied=preview.defaults_applied,
                    applied_rule_codes=preview.applied_rule_codes,
                    warnings=preview.warnings,
                    missing_fields=preview.missing_fields,
                    clarification_items=[item.model_dump(mode="json") for item in preview.clarification_items],
                    commit_allowed=preview.commit_allowed,
                    write_plan=preview.model_dump(mode="json"),
                    tables_touched=preview.tables_touched,
                    ui_message="Follow-up processed in the active conversation.",
                    debug_trace=debug_trace,
                    chat_messages=history,
                )

            history = _append_chat_message(
                request,
                role="assistant",
                message_type="assistant_clarification",
                title="Assistant",
                text=(
                    "I kept this in the same conversation, but your follow-up did not map to a concrete field update yet."
                ),
                bullets=[
                    "Please answer one of the required clarifications directly, or use New Session for a different student.",
                    *[item.question_text for item in active_preview.clarification_items],
                ],
            )
            return _render_dashboard(
                request,
                prompt=prompt,
                extraction=(
                    extracted_follow_up.model_dump(mode="json")
                    if extracted_follow_up is not None
                    else None
                ),
                session_id=active_session_id,
                normalized_payload=active_preview.normalized_payload.model_dump(mode="json"),
                defaults_applied=active_preview.defaults_applied,
                applied_rule_codes=active_preview.applied_rule_codes,
                warnings=active_preview.warnings,
                missing_fields=active_preview.missing_fields,
                clarification_items=clarification_payload,
                commit_allowed=active_preview.commit_allowed,
                write_plan=active_preview.model_dump(mode="json"),
                tables_touched=active_preview.tables_touched,
                ui_message="Active conversation retained. No business-table writes were made.",
                debug_trace=debug_trace,
                chat_messages=history,
            )
        except IntakeSessionNotFoundError:
            _set_active_session_id(request, None)
        except Exception as exc:
            return _render_dashboard_error(
                request,
                prompt=prompt,
                extraction=None,
                session_id=active_session_id,
                normalized_payload=None,
                defaults_applied={},
                applied_rule_codes=[],
                warnings=[],
                missing_fields=[],
                clarification_items=[],
                commit_allowed=False,
                write_plan=None,
                tables_touched=[],
                exception=exc,
                fallback_message=(
                    "Follow-up message could not be applied to the active session."
                ),
                fallback_stage="ui.analyze.followup",
                debug_trace=debug_trace,
            )

    pending_pre_session = _get_pre_session_state(request)
    if pending_pre_session is not None:
        previous_extraction = (
            pending_pre_session.get("extraction")
            if isinstance(pending_pre_session.get("extraction"), dict)
            else {}
        )
        previous_clarification_items = (
            pending_pre_session.get("clarification_items")
            if isinstance(pending_pre_session.get("clarification_items"), list)
            else []
        )

        inferred_answers = _derive_answers_from_prompt(
            prompt=prompt,
            clarification_items=previous_clarification_items,
        )
        fallback_answers = _derive_answers_from_plain_prompt(prompt)

        extracted_follow_up: StudentIntakeExtraction | None = None
        extraction_answers: dict[str, Any] = {}
        try:
            extracted_follow_up = await _extract_follow_up_with_timeout(
                orchestrator=orchestrator,
                prompt=prompt,
                timeout_seconds=settings.ui_orchestration_timeout_seconds,
            )
            extraction_answers = _derive_answers_from_extraction(
                prompt=prompt,
                extraction=extracted_follow_up,
            )
        except Exception:
            extraction_answers = {}

        merged_updates: dict[str, Any] = dict(fallback_answers)
        merged_updates.update(extraction_answers)
        merged_updates.update(inferred_answers)
        merged_updates.update(direct_answers)

        merged_extraction = dict(previous_extraction)
        allowed_fields = {
            "student_name",
            "grade",
            "academic_year_code",
            "writing_instrument",
            "stream_code",
            "elective_choices",
        }
        for key, value in merged_updates.items():
            if key in allowed_fields:
                merged_extraction[key] = value

        payload, normalized_extraction, pre_clarification_items, pre_warnings = (
            _materialize_payload_from_partial_extraction(
                workflow_service=workflow_service,
                session=session,
                partial_extraction=merged_extraction,
            )
        )

        if payload is None:
            _set_pre_session_state(
                request,
                {
                    "extraction": normalized_extraction,
                    "clarification_items": pre_clarification_items,
                },
            )
            if merged_updates:
                history = _append_chat_message(
                    request,
                    role="assistant",
                    message_type="assistant_interpretation",
                    title="Assistant",
                    text="I updated the pre-session details from your follow-up.",
                    bullets=[
                        f"{_format_field_key(key)}: {value}"
                        for key, value in merged_updates.items()
                    ],
                )
            else:
                history = _append_chat_message(
                    request,
                    role="assistant",
                    message_type="assistant_clarification",
                    title="Assistant",
                    text="I am still waiting for required details before opening the review session.",
                    bullets=[
                        str(item.get("question_text"))
                        for item in pre_clarification_items
                        if item.get("question_text")
                    ],
                )

            return _render_dashboard(
                request,
                prompt=prompt,
                extraction=normalized_extraction,
                session_id=None,
                normalized_payload=None,
                defaults_applied={},
                applied_rule_codes=[],
                warnings=pre_warnings,
                missing_fields=[
                    str(item.get("field_key"))
                    for item in pre_clarification_items
                    if item.get("field_key")
                ],
                clarification_items=pre_clarification_items,
                commit_allowed=False,
                write_plan=None,
                tables_touched=[],
                ui_message="Pre-session clarification updated. No business-table writes were made.",
                debug_trace=debug_trace,
                chat_messages=history,
            )

        try:
            analyze_response = workflow_service.analyze(session, payload)
            preview = workflow_service.preview(
                session,
                IntakePreviewRequest(session_id=analyze_response.session_id),
            )
        except Exception as exc:
            return _render_dashboard_error(
                request,
                prompt=prompt,
                extraction=normalized_extraction,
                session_id=None,
                normalized_payload=None,
                defaults_applied={},
                applied_rule_codes=[],
                warnings=pre_warnings,
                missing_fields=[],
                clarification_items=[],
                commit_allowed=False,
                write_plan=None,
                tables_touched=[],
                exception=exc,
                fallback_message=(
                    "Follow-up details were captured, but the review session could not be opened."
                ),
                fallback_stage="ui.analyze.presession",
                debug_trace=debug_trace,
            )

        _set_pre_session_state(request, None)
        history = _append_chat_message(
            request,
            role="assistant",
            message_type="assistant_interpretation",
            title="Assistant",
            text="Thanks, I now have enough information to open the review session.",
                bullets=[
                    f"{_format_field_key(key)}: {value}"
                    for key, value in normalized_extraction.items()
                    if value not in (None, "") and value != []
                ],
            )
        if preview.clarification_items:
            history = _append_chat_message(
                request,
                role="assistant",
                message_type="assistant_clarification",
                title="Assistant",
                text="Next, I need the remaining mandatory fields for this session.",
                bullets=[item.question_text for item in preview.clarification_items],
            )
        else:
            history = _append_chat_message(
                request,
                role="assistant",
                message_type="assistant_preview_ready",
                title="Assistant",
                text="The preview is ready. No business-table writes have been made yet.",
                bullets=["Review proposed changes in the side panel before approval."],
            )

        return _render_dashboard(
            request,
            prompt=prompt,
            extraction=normalized_extraction,
            session_id=analyze_response.session_id,
            normalized_payload=preview.normalized_payload.model_dump(mode="json"),
            defaults_applied=preview.defaults_applied,
            applied_rule_codes=preview.applied_rule_codes,
            warnings=preview.warnings,
            missing_fields=preview.missing_fields,
            clarification_items=[item.model_dump(mode="json") for item in preview.clarification_items],
            commit_allowed=preview.commit_allowed,
            write_plan=preview.model_dump(mode="json"),
            tables_touched=preview.tables_touched,
            ui_message="Review session opened from conversational clarifications.",
            debug_trace=debug_trace,
            chat_messages=history,
        )

    if not prompt and direct_answers:
        history = _append_chat_message(
            request,
            role="assistant",
            message_type="assistant_clarification",
            title="Assistant",
            text="I could not map these answers because there is no active clarification context.",
            bullets=["Start a prompt first, then I can apply follow-up answers in the same conversation."],
        )
        return _render_dashboard(
            request,
            prompt="",
            extraction=None,
            session_id=None,
            normalized_payload=None,
            defaults_applied={},
            applied_rule_codes=[],
            warnings=[],
            missing_fields=[],
            clarification_items=[],
            commit_allowed=False,
            write_plan=None,
            tables_touched=[],
            ui_message="No active session context for direct clarification answers.",
            debug_trace=debug_trace,
            chat_messages=history,
        )

    try:
        orchestration = await asyncio.wait_for(
            orchestrator.orchestrate_async(
                session,
                NaturalLanguageIntakeRequest(prompt=prompt, auto_commit=False),
            ),
            timeout=settings.ui_orchestration_timeout_seconds,
        )
    except TimeoutError as exc:
        return _render_dashboard_error(
            request,
            prompt=prompt,
            extraction=None,
            session_id=None,
            normalized_payload=None,
            defaults_applied={},
            applied_rule_codes=[],
            warnings=[],
            missing_fields=[],
            clarification_items=[],
            commit_allowed=False,
            write_plan=None,
            tables_touched=[],
            exception=exc,
            fallback_message=(
                "Analysis timed out while contacting the extraction/orchestration model. "
                "No business-table writes were performed."
            ),
            fallback_stage="ui.analyze.timeout",
            debug_trace=debug_trace,
        )
    except Exception as exc:
        return _render_dashboard_error(
            request,
            prompt=prompt,
            extraction=None,
            session_id=None,
            normalized_payload=None,
            defaults_applied={},
            applied_rule_codes=[],
            warnings=[],
            missing_fields=[],
            clarification_items=[],
            commit_allowed=False,
            write_plan=None,
            tables_touched=[],
            exception=exc,
            fallback_message=(
                "Analysis could not be completed for this prompt. "
                "No business-table writes were performed."
            ),
            fallback_stage="ui.analyze.orchestrate",
            debug_trace=debug_trace,
        )

    extraction = orchestration.extraction.model_dump(mode="json")
    clarification_items = [item.model_dump(mode="json") for item in orchestration.clarification_items]
    normalized_payload = (
        orchestration.normalized_payload.model_dump(mode="json")
        if orchestration.normalized_payload is not None
        else None
    )
    _append_debug_event(
        debug_trace,
        stage="ui.analyze.extraction",
        session_id=orchestration.session_id,
        payload={"extraction": extraction},
    )
    _append_debug_event(
        debug_trace,
        stage="ui.analyze.normalized",
        session_id=orchestration.session_id,
        payload={"normalized_payload": normalized_payload},
    )
    _log_stage(
        stage="ui.analyze.extraction",
        session_id=orchestration.session_id,
        payload={"extraction": extraction},
    )

    history = _append_chat_message(
        request,
        role="assistant",
        message_type="assistant_interpretation",
        title="Assistant",
        text="Here is what I understood from your prompt.",
        bullets=[
            f"{_format_field_key(key)}: {value}"
            for key, value in extraction.items()
            if key in {"student_name", "grade", "academic_year_code", "stream_code", "writing_instrument"}
            and value not in {None, ""}
        ],
    )

    if orchestration.session_id is None:
        payload_from_extraction, extracted_normalized, extracted_clarifications, extraction_warnings = (
            _materialize_payload_from_partial_extraction(
                workflow_service=workflow_service,
                session=session,
                partial_extraction=extraction,
            )
        )
        effective_warnings = list(orchestration.warnings)
        for warning in extraction_warnings:
            if warning not in effective_warnings:
                effective_warnings.append(warning)
        effective_clarification_items = clarification_items or extracted_clarifications

        if payload_from_extraction is not None and not clarification_items:
            try:
                analyze_response = workflow_service.analyze(session, payload_from_extraction)
                preview = workflow_service.preview(
                    session,
                    IntakePreviewRequest(session_id=analyze_response.session_id),
                )
            except Exception as exc:
                return _render_dashboard_error(
                    request,
                    prompt=prompt,
                    extraction=extracted_normalized,
                    session_id=None,
                    normalized_payload=normalized_payload,
                    defaults_applied=orchestration.defaults_applied,
                    applied_rule_codes=orchestration.applied_rule_codes,
                    warnings=effective_warnings,
                    missing_fields=[],
                    clarification_items=effective_clarification_items,
                    commit_allowed=False,
                    write_plan=None,
                    tables_touched=[],
                    exception=exc,
                    fallback_message=(
                        "I understood the prompt but could not open the review session."
                    ),
                    fallback_stage="ui.analyze.bootstrap_session",
                    debug_trace=debug_trace,
                )

            history = _append_chat_message(
                request,
                role="assistant",
                message_type="assistant_preview_ready",
                title="Assistant",
                text="I opened the review session and generated preview.",
                bullets=[
                    "No business-table writes have been made yet.",
                    *(
                        [item.question_text for item in preview.clarification_items]
                        if preview.clarification_items
                        else ["Session is ready for review and approval checks."]
                    ),
                ],
            )
            return _render_dashboard(
                request,
                prompt=prompt,
                extraction=extracted_normalized,
                session_id=analyze_response.session_id,
                normalized_payload=preview.normalized_payload.model_dump(mode="json"),
                defaults_applied=preview.defaults_applied,
                applied_rule_codes=preview.applied_rule_codes,
                warnings=preview.warnings,
                missing_fields=preview.missing_fields,
                clarification_items=[item.model_dump(mode="json") for item in preview.clarification_items],
                commit_allowed=preview.commit_allowed,
                write_plan=preview.model_dump(mode="json"),
                tables_touched=preview.tables_touched,
                ui_message="Review session opened from extracted prompt details.",
                debug_trace=debug_trace,
                chat_messages=history,
            )

        _set_pre_session_state(
            request,
            {
                "extraction": extracted_normalized,
                "clarification_items": effective_clarification_items,
            },
        )
        clarification_bullets = [
            str(item.get("question_text"))
            for item in effective_clarification_items
            if item.get("question_text")
        ]
        if not clarification_bullets:
            clarification_bullets = [
                "Please provide the required missing details to continue."
            ]
        history = _append_chat_message(
            request,
            role="assistant",
            message_type="assistant_clarification",
            title="Assistant",
            text="I need clarification before a review session can be opened.",
            bullets=clarification_bullets,
        )
        return _render_dashboard(
            request,
            prompt=prompt,
            extraction=extracted_normalized,
            session_id=None,
            normalized_payload=normalized_payload,
            defaults_applied=orchestration.defaults_applied,
            applied_rule_codes=orchestration.applied_rule_codes,
            warnings=effective_warnings,
            missing_fields=[],
            clarification_items=effective_clarification_items,
            commit_allowed=False,
            write_plan=None,
            ui_message="Clarification is required before a review session can be opened.",
            debug_trace=debug_trace,
            chat_messages=history,
        )
    _set_pre_session_state(request, None)
    try:
        preview = workflow_service.preview(
            session,
            IntakePreviewRequest(session_id=orchestration.session_id),
        )
    except Exception as exc:
        return _render_dashboard_error(
            request,
            prompt=prompt,
            extraction=extraction,
            session_id=orchestration.session_id,
            normalized_payload=normalized_payload,
            defaults_applied=orchestration.defaults_applied,
            applied_rule_codes=orchestration.applied_rule_codes,
            warnings=orchestration.warnings,
            missing_fields=[],
            clarification_items=clarification_items,
            commit_allowed=False,
            write_plan=None,
            tables_touched=[],
            exception=exc,
            fallback_message=(
                "Preview could not be generated from the analyzed payload. "
                "No business-table writes were performed."
            ),
            fallback_stage="ui.analyze.preview",
            debug_trace=debug_trace,
        )

    _append_debug_event(
        debug_trace,
        stage="ui.analyze.preview",
        session_id=preview.session_id,
        payload={
            "commit_allowed": preview.commit_allowed,
            "missing_fields": preview.missing_fields,
            "warnings": preview.warnings,
            "applied_rule_codes": preview.applied_rule_codes,
            "defaults_applied": preview.defaults_applied,
        },
    )
    _log_stage(
        stage="ui.analyze.preview",
        session_id=preview.session_id,
        payload={
            "commit_allowed": preview.commit_allowed,
            "missing_fields": preview.missing_fields,
            "warnings": preview.warnings,
            "applied_rule_codes": preview.applied_rule_codes,
            "defaults_applied": preview.defaults_applied,
        },
    )

    if preview.clarification_items:
        history = _append_chat_message(
            request,
            role="assistant",
            message_type="assistant_clarification",
            title="Assistant",
            text="I found the core details but still need clarifications before commit.",
            bullets=[item.question_text for item in preview.clarification_items],
        )
    else:
        history = _append_chat_message(
            request,
            role="assistant",
            message_type="assistant_preview_ready",
            title="Assistant",
            text="The preview is ready. No business-table writes have been made yet.",
            bullets=["Review proposed changes in the side panel before approval."],
        )

    return _render_dashboard(
        request,
        prompt=prompt,
        extraction=extraction,
        session_id=orchestration.session_id,
        normalized_payload=preview.normalized_payload.model_dump(mode="json"),
        defaults_applied=preview.defaults_applied,
        applied_rule_codes=preview.applied_rule_codes,
        warnings=preview.warnings,
        missing_fields=preview.missing_fields,
        clarification_items=[item.model_dump(mode="json") for item in preview.clarification_items],
        commit_allowed=preview.commit_allowed,
        write_plan=preview.model_dump(mode="json"),
        tables_touched=preview.tables_touched,
        ui_message="Preview generated. No database changes have been made yet.",
        debug_trace=debug_trace,
        chat_messages=history,
    )


@router.post("/clarify", response_class=HTMLResponse)
async def ui_submit_clarifications(
    request: Request,
    session: Session = Depends(get_session),
) -> Response:
    """Apply clarification answers and regenerate deterministic preview."""

    if not _is_authenticated(request):
        return _redirect_to_login()

    debug_trace: list[dict[str, Any]] = []
    form = await request.form()
    session_id_raw = str(form.get("session_id", "")).strip()
    prompt = str(form.get("prompt", "")).strip()
    extraction = _parse_extraction(str(form.get("extraction_json", "")))

    try:
        session_id = UUID(session_id_raw)
    except ValueError:
        history = _append_chat_message(
            request,
            role="assistant",
            message_type="system_status",
            title="System",
            text="Invalid review session id for clarification.",
        )
        return _render_dashboard(
            request,
            prompt=prompt,
            extraction=extraction,
            session_id=None,
            normalized_payload=None,
            defaults_applied={},
            applied_rule_codes=[],
            warnings=[],
            missing_fields=[],
            clarification_items=[],
            commit_allowed=False,
            write_plan=None,
            ui_error="Invalid review session id for clarification.",
            ui_error_panel=_build_ui_error_panel(
                message="Invalid review session id for clarification.",
                stage="ui.clarify.request",
                session_id=None,
                retry_safe=True,
                business_tables_written=False,
            ),
            debug_trace=debug_trace,
            chat_messages=history,
        )

    workflow_service = IntakeWorkflowService()
    form_payload = {key: value for key, value in form.multi_items()}
    answers = _build_clarification_answers(form_payload)
    if answers:
        history = _append_chat_message(
            request,
            role="user",
            message_type="user_prompt",
            title="You",
            text="Applied clarification answers.",
            bullets=[f"{_format_field_key(key)}: {value}" for key, value in answers.items()],
        )
    else:
        history = _get_chat_history(request)
    _append_debug_event(
        debug_trace,
        stage="ui.clarify.request",
        session_id=session_id,
        payload={"answers": answers},
    )
    _log_stage(
        stage="ui.clarify.request",
        session_id=session_id,
        payload={"answers": answers},
    )

    if not answers:
        try:
            preview = workflow_service.preview(
                session,
                IntakePreviewRequest(session_id=session_id),
            )
        except Exception as exc:
            return _render_dashboard_error(
                request,
                prompt=prompt,
                extraction=extraction,
                session_id=session_id,
                normalized_payload=None,
                defaults_applied={},
                applied_rule_codes=[],
                warnings=[],
                missing_fields=[],
                clarification_items=[],
                commit_allowed=False,
                write_plan=None,
                tables_touched=[],
                exception=exc,
                fallback_message=(
                    "Preview could not be regenerated because clarification answers were missing."
                ),
                fallback_stage="ui.clarify.preview",
                debug_trace=debug_trace,
            )

        return _render_dashboard(
            request,
            prompt=prompt,
            extraction=extraction,
            session_id=session_id,
            normalized_payload=preview.normalized_payload.model_dump(mode="json"),
            defaults_applied=preview.defaults_applied,
            applied_rule_codes=preview.applied_rule_codes,
            warnings=preview.warnings,
            missing_fields=preview.missing_fields,
            clarification_items=[item.model_dump(mode="json") for item in preview.clarification_items],
            commit_allowed=preview.commit_allowed,
            write_plan=preview.model_dump(mode="json"),
            tables_touched=preview.tables_touched,
            ui_error="At least one clarification answer is required.",
            ui_error_panel=_build_ui_error_panel(
                message="At least one clarification answer is required.",
                stage="ui.clarify.request",
                session_id=session_id,
                retry_safe=True,
                business_tables_written=False,
            ),
            debug_trace=debug_trace,
            chat_messages=history,
        )

    try:
        workflow_service.clarify(
            session,
            IntakeClarifyRequest(session_id=session_id, answers=answers),
        )
        preview = workflow_service.preview(
            session,
            IntakePreviewRequest(session_id=session_id),
        )
    except Exception as exc:
        return _render_dashboard_error(
            request,
            prompt=prompt,
            extraction=extraction,
            session_id=session_id,
            normalized_payload=None,
            defaults_applied={},
            applied_rule_codes=[],
            warnings=[],
            missing_fields=[],
            clarification_items=[],
            commit_allowed=False,
            write_plan=None,
            tables_touched=[],
            exception=exc,
            fallback_message=(
                "Preview could not be regenerated after clarification. "
                "No business-table writes were performed."
            ),
            fallback_stage="ui.clarify.apply",
            debug_trace=debug_trace,
        )

    _append_debug_event(
        debug_trace,
        stage="ui.clarify.preview",
        session_id=preview.session_id,
        payload={
            "missing_fields": preview.missing_fields,
            "warnings": preview.warnings,
            "commit_allowed": preview.commit_allowed,
        },
    )
    _log_stage(
        stage="ui.clarify.preview",
        session_id=preview.session_id,
        payload={
            "missing_fields": preview.missing_fields,
            "warnings": preview.warnings,
            "commit_allowed": preview.commit_allowed,
        },
    )

    return _render_dashboard(
        request,
        prompt=prompt,
        extraction=extraction,
        session_id=session_id,
        normalized_payload=preview.normalized_payload.model_dump(mode="json"),
        defaults_applied=preview.defaults_applied,
        applied_rule_codes=preview.applied_rule_codes,
        warnings=preview.warnings,
        missing_fields=preview.missing_fields,
        clarification_items=[item.model_dump(mode="json") for item in preview.clarification_items],
        commit_allowed=preview.commit_allowed,
        write_plan=preview.model_dump(mode="json"),
        tables_touched=preview.tables_touched,
        ui_message="Clarification answers applied. Preview regenerated with no business-table writes.",
        debug_trace=debug_trace,
        chat_messages=_append_chat_message(
            request,
            role="assistant",
            message_type=(
                "assistant_preview_ready"
                if preview.commit_allowed and not preview.clarification_items
                else "assistant_clarification"
            ),
            title="Assistant",
            text=(
                "Clarifications applied. The preview is ready for approval."
                if preview.commit_allowed and not preview.clarification_items
                else "Clarifications applied. I still need additional details before commit."
            ),
            bullets=[
                item.question_text
                for item in preview.clarification_items
            ],
        ),
    )


@router.post("/commit", response_class=HTMLResponse)
async def ui_commit_reviewed_session(
    request: Request,
    session: Session = Depends(get_session),
) -> Response:
    """Commit reviewed session only after explicit approval checkbox confirmation."""

    if not _is_authenticated(request):
        return _redirect_to_login()

    debug_trace: list[dict[str, Any]] = []
    form = await request.form()
    session_id_raw = str(form.get("session_id", "")).strip()
    prompt = str(form.get("prompt", "")).strip()
    extraction = _parse_extraction(str(form.get("extraction_json", "")))
    approved = str(form.get("approval_confirmed", "")).lower() in {"on", "true", "1", "yes"}
    history = _append_chat_message(
        request,
        role="user",
        message_type="user_prompt",
        title="You",
        text=(
            "Please commit the reviewed session."
            if approved
            else "Attempted commit without approval."
        ),
    )

    try:
        session_id = UUID(session_id_raw)
    except ValueError:
        return _render_dashboard(
            request,
            prompt=prompt,
            extraction=extraction,
            session_id=None,
            normalized_payload=None,
            defaults_applied={},
            applied_rule_codes=[],
            warnings=[],
            missing_fields=[],
            clarification_items=[],
            commit_allowed=False,
            write_plan=None,
            ui_error="Invalid review session id for commit.",
            ui_error_panel=_build_ui_error_panel(
                message="Invalid review session id for commit.",
                stage="ui.commit.request",
                session_id=None,
                retry_safe=True,
                business_tables_written=False,
            ),
            debug_trace=debug_trace,
            chat_messages=history,
        )

    workflow_service = IntakeWorkflowService()
    _append_debug_event(
        debug_trace,
        stage="ui.commit.request",
        session_id=session_id,
        payload={"approval_confirmed": approved},
    )
    _log_stage(
        stage="ui.commit.request",
        session_id=session_id,
        payload={"approval_confirmed": approved},
    )
    try:
        preview = workflow_service.preview(
            session,
            IntakePreviewRequest(session_id=session_id),
        )
    except Exception as exc:
        return _render_dashboard_error(
            request,
            prompt=prompt,
            extraction=extraction,
            session_id=session_id,
            normalized_payload=None,
            defaults_applied={},
            applied_rule_codes=[],
            warnings=[],
            missing_fields=[],
            clarification_items=[],
            commit_allowed=False,
            write_plan=None,
            tables_touched=[],
            exception=exc,
            fallback_message=(
                "Commit review could not continue because preview failed to load."
            ),
            fallback_stage="ui.commit.preview",
            debug_trace=debug_trace,
        )

    if not approved:
        history = _append_chat_message(
            request,
            role="assistant",
            message_type="assistant_commit_failure",
            title="Assistant",
            text="Commit is blocked until you confirm approval.",
        )
        return _render_dashboard(
            request,
            prompt=prompt,
            extraction=extraction,
            session_id=session_id,
            normalized_payload=preview.normalized_payload.model_dump(mode="json"),
            defaults_applied=preview.defaults_applied,
            applied_rule_codes=preview.applied_rule_codes,
            warnings=preview.warnings,
            missing_fields=preview.missing_fields,
            clarification_items=[item.model_dump(mode="json") for item in preview.clarification_items],
            commit_allowed=preview.commit_allowed,
            write_plan=preview.model_dump(mode="json"),
            tables_touched=preview.tables_touched,
            ui_error="Approval checkbox is required before commit.",
            ui_error_panel=_build_ui_error_panel(
                message="Approval checkbox is required before commit.",
                stage="ui.commit.request",
                session_id=session_id,
                retry_safe=True,
                business_tables_written=False,
            ),
            debug_trace=debug_trace,
            chat_messages=history,
        )

    if not preview.commit_allowed:
        history = _append_chat_message(
            request,
            role="assistant",
            message_type="assistant_commit_failure",
            title="Assistant",
            text="I am blocked from committing until required clarifications are resolved.",
            bullets=[item.question_text for item in preview.clarification_items],
        )
        return _render_dashboard(
            request,
            prompt=prompt,
            extraction=extraction,
            session_id=session_id,
            normalized_payload=preview.normalized_payload.model_dump(mode="json"),
            defaults_applied=preview.defaults_applied,
            applied_rule_codes=preview.applied_rule_codes,
            warnings=preview.warnings,
            missing_fields=preview.missing_fields,
            clarification_items=[item.model_dump(mode="json") for item in preview.clarification_items],
            commit_allowed=preview.commit_allowed,
            write_plan=preview.model_dump(mode="json"),
            tables_touched=preview.tables_touched,
            ui_error="Commit not allowed until required clarifications are resolved.",
            ui_error_panel=_build_ui_error_panel(
                message="Commit not allowed until required clarifications are resolved.",
                stage="ui.commit.precondition",
                session_id=session_id,
                retry_safe=True,
                business_tables_written=False,
            ),
            debug_trace=debug_trace,
            chat_messages=history,
        )

    try:
        commit_response = workflow_service.commit(
            session,
            IntakeCommitRequest(session_id=session_id),
        )
    except Exception as exc:
        return _render_dashboard_error(
            request,
            prompt=prompt,
            extraction=extraction,
            session_id=session_id,
            normalized_payload=preview.normalized_payload.model_dump(mode="json"),
            defaults_applied=preview.defaults_applied,
            applied_rule_codes=preview.applied_rule_codes,
            warnings=preview.warnings,
            missing_fields=preview.missing_fields,
            clarification_items=[item.model_dump(mode="json") for item in preview.clarification_items],
            commit_allowed=preview.commit_allowed,
            write_plan=preview.model_dump(mode="json"),
            tables_touched=preview.tables_touched,
            exception=exc,
            fallback_message="Commit failed and was rolled back. No partial business writes were kept.",
            fallback_stage="ui.commit.transaction",
            debug_trace=debug_trace,
        )

    _append_debug_event(
        debug_trace,
        stage="ui.commit.result",
        session_id=session_id,
        payload=commit_response.model_dump(mode="json"),
    )
    _log_stage(
        stage="ui.commit.result",
        session_id=session_id,
        payload=commit_response.model_dump(mode="json"),
    )

    return _render_dashboard(
        request,
        prompt=prompt,
        extraction=extraction,
        session_id=session_id,
        normalized_payload=preview.normalized_payload.model_dump(mode="json"),
        defaults_applied=preview.defaults_applied,
        applied_rule_codes=preview.applied_rule_codes,
        warnings=preview.warnings,
        missing_fields=preview.missing_fields,
        clarification_items=[item.model_dump(mode="json") for item in preview.clarification_items],
        commit_allowed=preview.commit_allowed,
        write_plan=preview.model_dump(mode="json"),
        tables_touched=preview.tables_touched,
        commit_result=commit_response.model_dump(mode="json"),
        ui_message="Commit succeeded. Deterministic transaction has been applied.",
        debug_trace=debug_trace,
        chat_messages=_append_chat_message(
            request,
            role="assistant",
            message_type=(
                "assistant_commit_success"
                if commit_response.committed
                else "assistant_commit_failure"
            ),
            title="Assistant",
            text=(
                "Commit completed successfully. Student, enrollment, and subjects were updated."
                if commit_response.committed
                else "Commit is still blocked. Resolve remaining clarifications first."
            ),
            bullets=[
                f"Student ID: {commit_response.student_id}" if commit_response.student_id else "",
                f"Enrollment ID: {commit_response.enrollment_id}" if commit_response.enrollment_id else "",
            ],
        ),
    )


@router.get("/sessions", response_class=HTMLResponse)
def ui_sessions(
    request: Request,
    session: Session = Depends(get_session),
) -> Response:
    """List recent intake/review sessions for local QA traceability."""

    if not _is_authenticated(request):
        return _redirect_to_login()

    _log_stage(stage="ui.sessions.list")
    rows = session.exec(
        select(IntakeSession).order_by(IntakeSession.created_at.desc()).limit(50)
    ).all()

    sessions_payload = [
        {
            "id": str(row.id),
            "session_key": row.session_key,
            "status": row.status.value,
            "review_status": _status_label(row.status),
            "created_at": row.created_at,
            "completed_at": row.completed_at,
        }
        for row in rows
    ]

    return templates.TemplateResponse(
        request=request,
        name="ui/sessions.html",
        context={
            "request": request,
            "sessions": sessions_payload,
        },
    )


@router.get("/sessions/{session_id}", response_class=HTMLResponse)
def ui_session_detail(
    session_id: UUID,
    request: Request,
    session: Session = Depends(get_session),
) -> Response:
    """Render read-only details for one intake session and clarifications."""

    if not _is_authenticated(request):
        return _redirect_to_login()

    _log_stage(stage="ui.sessions.detail", session_id=session_id)
    intake_session = session.get(IntakeSession, session_id)
    if intake_session is None:
        return templates.TemplateResponse(
            request=request,
            name="ui/session_detail.html",
            context={
                "request": request,
                "session_found": False,
                "session_id": str(session_id),
            },
            status_code=status.HTTP_404_NOT_FOUND,
        )

    clarification_rows = session.exec(
        select(ClarificationItem)
        .where(ClarificationItem.intake_session_id == session_id)
        .order_by(ClarificationItem.created_at.asc())
    ).all()

    raw_payload: Any = intake_session.raw_input_text
    normalized_payload: Any = intake_session.normalized_input_text
    try:
        raw_payload = json.loads(intake_session.raw_input_text)
    except Exception:
        raw_payload = intake_session.raw_input_text
    if intake_session.normalized_input_text:
        try:
            normalized_payload = json.loads(intake_session.normalized_input_text)
        except Exception:
            normalized_payload = intake_session.normalized_input_text

    return templates.TemplateResponse(
        request=request,
        name="ui/session_detail.html",
        context={
            "request": request,
            "session_found": True,
            "session": intake_session,
            "session_id": str(intake_session.id),
            "review_status": _status_label(intake_session.status),
            "raw_payload": raw_payload,
            "normalized_payload": normalized_payload,
            "clarification_items": clarification_rows,
            "clarification_status_pending": ClarificationStatus.PENDING.value,
            "clarification_status_answered": ClarificationStatus.ANSWERED.value,
            "clarification_status_skipped": ClarificationStatus.SKIPPED.value,
        },
    )
