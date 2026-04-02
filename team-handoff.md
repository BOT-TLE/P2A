# Team Handoff Guide

This document is the quickest way for a new engineer or reviewer to understand how the current system works end to end.

## 1) System Purpose

This project is a local-first backend and review UI for safe student enrollment updates:

1. Accept natural-language or structured intake input.
2. Extract/normalize into typed fields.
3. Run deterministic rules and policy checks.
4. Generate clarifications when required fields are missing/invalid.
5. Show a preview of proposed database writes.
6. Commit only after explicit approval.

Core guarantee:
- LLM/orchestration never writes directly to business tables.
- Final writes happen only through deterministic transaction services.

## 2) Current Implementation Status

Implemented:
- FastAPI + SQLModel + Alembic + PostgreSQL baseline.
- Reference/policy/transaction/audit schema.
- Deterministic decision engine.
- Intake workflow endpoints (`analyze`, `clarify`, `preview`, `commit`).
- Natural-language extraction/orchestration (Instructor + PydanticAI).
- Local auth + chat-style review UI with approval-gated commit.
- Automated unit/integration/e2e tests.

Partially implemented / deferred:
- JSON Logic adapter runtime: interface exists, full runtime not active.
- OPA adapter runtime: interface exists, full runtime not active.
- Production auth/authorization and cloud deployment concerns.

## 3) High-Level Architecture

### Runtime layers

1. `app/api/`:
- `intake.py`: structured flow endpoints.
- `natural_language.py`: NL endpoint wrapper.
- `health.py`: health check.

2. `app/llm/`:
- `extractor.py`: Instructor schema extraction.
- `orchestrator.py`: PydanticAI orchestration.
- `provider.py`: Azure OpenAI client/provider wiring.

3. `app/services/`:
- `enrollment_decision_service.py`: deterministic rules, normalization, clarifications.
- `intake_workflow_service.py`: session lifecycle, preview generation, transactional commit.
- `policy_adapter.py` + adapters: policy execution abstraction.

4. `app/models/` and `alembic/`:
- SQLModel entities and migration history.

5. `app/ui/` + `app/templates/ui/` + `app/static/ui.css`:
- local login + chat review + preview panel + approval gate.

## 4) End-to-End Flows

### A. Structured API flow

1. `POST /intake/analyze`
- stores/updates `intake_sessions`
- runs deterministic decision engine
- returns `commit_allowed`, missing fields, clarifications, warnings

2. `POST /intake/clarify`
- applies provided clarification answers
- re-runs deterministic checks
- returns updated preview eligibility

3. `POST /intake/preview`
- returns proposed write plan only
- no business-table writes

4. `POST /intake/commit`
- blocked unless session is commit-eligible
- single transaction:
  - upsert `students`
  - upsert `enrollments`
  - replace `enrollment_subjects`
  - finalize audit/session state
- rollback on any error

### B. Natural-language flow

1. Prompt -> `StudentIntakeExtraction` via Instructor.
2. Orchestrator prepares/updates typed payload.
3. Deterministic services decide defaults, requirements, clarifications.
4. Commit only through transaction service (never directly by LLM).

### C. UI flow (`/ui`)

1. Local login (`/ui/login`) with env-based credentials.
2. User sends prompt from chat composer.
3. Assistant thread shows interpretation + clarification cards.
4. Side panel shows deterministic preview/write plan.
5. Approval checkbox + Commit button enforce manual gate.

Important:
- Analyze/clarify are read-only for business tables.
- Approval + commit required for actual enrollment write.

## 5) Rules Currently Enforced (Student v1)

- Grades 1-5: pen not required.
- Grades 6-10: pen required; defaults to `pen` when missing.
- Grades 9-10: exactly one language elective from configured elective group.
- Grades 11-12: stream required.
- For valid stream in 11/12: subjects derived from stream templates.
- Unknown/invalid extracted values should become warnings + clarifications, not direct commits.

See:
- `seed-data.md`
- `schema.md`

## 6) Local Setup and Run Commands

From project root:

```powershell
Copy-Item .env.example .env
uv sync --all-groups
docker compose up -d postgres
uv run alembic upgrade head
uv run python -m app.seeds.seed_data
uv run pytest
uv run uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Open:
- UI login: `http://127.0.0.1:8000/ui/login`
- Swagger: `http://127.0.0.1:8000/docs`
- ReDoc: `http://127.0.0.1:8000/redoc`

## 7) Required Environment Variables

See `.env.example` for full list.

Critical:
- `DATABASE_URL`
- `TEST_DATABASE_URL`
- `LOCAL_UI_USERNAME`
- `LOCAL_UI_PASSWORD`
- `UI_SESSION_SECRET`
- `AZURE_OPENAI_API_KEY`
- `AZURE_OPENAI_BASE_URL` (must end with `/openai/v1/`)
- `AZURE_OPENAI_MODEL`

Timeout controls:
- `AZURE_OPENAI_TIMEOUT_SECONDS`
- `UI_ORCHESTRATION_TIMEOUT_SECONDS`

## 8) Test Strategy

Main suites:
- `app/tests/test_phase1_schema.py`: schema/migration basics.
- `app/tests/test_phase2_decision_service.py`: deterministic rule behavior.
- `app/tests/test_phase3_intake_api.py`: structured API flow.
- `app/tests/test_phase4_nl_orchestration.py`: NL orchestration contracts.
- `app/tests/test_phase6_ui_review_flow.py`: UI auth/preview/approval/commit and graceful error handling.
- `app/tests/integration/test_phase5_workflow_integrity.py`: integration integrity checks.

Run all:

```powershell
uv run pytest
```

## 9) Known Constraints / Review Focus Points

Please prioritize review feedback on:

1. Deterministic correctness:
- grade/stream/elective requirements
- subject derivation behavior
- invalid reference handling

2. Transaction safety:
- no partial writes
- commit precondition enforcement
- preview/commit drift risk

3. Session robustness:
- clarify flow continuity
- stale session edge cases
- audit payload durability

4. LLM boundary safety:
- no direct ORM writes from LLM paths
- orchestration strictly delegates to typed services

5. Config/startup behavior:
- current startup validates Azure config (known design choice to revisit if non-NL mode should boot without Azure)

## 10) Suggested Team Review Checklist

1. Run fresh setup from this doc and verify app boots.
2. Execute grade 10 flow (requires language elective clarification).
3. Execute grade 11/12 flow without stream (commit blocked).
4. Verify preview does not write business tables.
5. Verify commit writes expected records and updates session status.
6. Verify ambiguous/invalid extraction yields clarification, not silent guessing.
7. Verify tests pass locally.

## 11) Where To Read Next

1. `README.md` (quick runbook + links)
2. `architecture.md` (design boundaries)
3. `schema.md` (table-level model)
4. `seed-data.md` (reference/policy seed assumptions)
5. `example-api-calls.md` (request/response usage)
6. `troubleshooting.md` (common local issues)
