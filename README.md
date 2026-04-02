# Student Enrollment Review Agent (Local-First)

This repository contains a local-first backend + review UI for **safe, deterministic student enrollment updates**.

The system supports:
- structured payload intake,
- natural-language intake extraction,
- deterministic rule validation,
- clarification workflow,
- preview of planned database writes,
- explicit human approval,
- transactional commit with rollback safety.

## 1) Why This Project Exists

The core problem: business users describe updates in natural language, but production data needs structured, auditable, transaction-safe writes.

This project bridges that gap by enforcing a strict architecture:
1. Extract intent from input (structured or natural language).
2. Validate and normalize deterministically.
3. Ask clarifications when required data is missing/invalid.
4. Show exact write preview before commit.
5. Commit only after explicit approval through a transactional service layer.

## 2) Non-Negotiable Safety Principles

- LLM/agent **never writes directly** to business tables.
- All writes go through deterministic typed service methods.
- Analyze/clarify/preview are read-only for business tables.
- Commit runs in one DB transaction and rolls back on failure.
- Rules live in backend logic/policy data, not hidden in prompt text.

## 3) Tech Stack

- Python 3.12
- FastAPI
- SQLModel
- Alembic
- PostgreSQL (Docker local)
- pytest
- uv
- Instructor (schema-first extraction)
- PydanticAI (orchestration)

## 4) Current Scope (Implemented)

### Core platform
- relational schema + migration pipeline
- seeded reference/policy dataset
- deterministic decision and clarification engine
- analyze -> clarify -> preview -> commit API flow
- natural-language endpoint with orchestration safety boundaries
- local login-protected chat-style review UI
- approval-gated commit with write-plan panel
- diagnostics-friendly error handling + structured logs
- automated tests (unit + integration + e2e)

### Student domain rules (v1)
- Grades 1-5: pen not required
- Grades 6-10: pen required (default `pen` if missing)
- Grades 9-10: exactly one language elective required from configured group
- Grades 11-12: stream required
- Grades 11-12: stream subject templates derive required subject base

## 5) Intentionally Deferred

- Full JSON Logic runtime execution (adapter interface exists)
- Full OPA runtime execution (adapter interface exists)
- Production-grade auth/authorization
- Cloud deployment and CI/CD hardening
- Non-student domains (CRM expansion)

## 6) Repository Structure

```text
app/
  api/             # FastAPI routes (health, intake, natural-language, ui)
  core/            # settings/config
  db/              # SQLModel metadata/session helpers
  llm/             # provider + extractor + orchestrator
  models/          # SQLModel entities (reference/policy/transaction/audit)
  schemas/         # Pydantic request/response contracts
  services/        # deterministic decision + workflow transaction services
  seeds/           # idempotent baseline data loader
  static/          # UI static assets
  templates/       # Jinja templates
  tests/           # unit/integration/e2e test suites
  ui/              # UI router + in-memory conversation state
alembic/
  versions/        # migration history
```

## 7) Database Design Overview

Data is separated into four groups:

1. **Reference data**
- `academic_years`, `grade_levels`, `streams`, `subjects`, `elective_groups`, `elective_group_subjects`, `stream_subject_templates`

2. **Policy data**
- `grade_policies`, `rule_definitions`, `rule_targets`

3. **Transactional data**
- `students`, `enrollments`, `enrollment_subjects`

4. **Audit/session data**
- `intake_sessions`, `clarification_items`

Key uniqueness/indexes:
- `students.external_student_code` unique index
- `enrollments(student_id, academic_year_id)` unique index
- `enrollment_subjects(enrollment_id, subject_id)` unique index

Detailed schema docs: [schema.md](schema.md)

## 8) End-to-End Flow

### A) Structured API flow
1. `POST /intake/analyze`
2. `POST /intake/clarify` (if needed)
3. `POST /intake/preview`
4. `POST /intake/commit` (only when commit-eligible)

### B) Natural-language flow
1. Prompt -> `StudentIntakeExtraction` (Instructor)
2. Orchestration -> typed service calls (PydanticAI)
3. Deterministic decision + clarification generation
4. Preview state returned
5. Commit only via deterministic workflow service

### C) UI flow
1. Login (`/ui/login`)
2. Prompt analyze from chat composer
3. Clarifications answered inline
4. Review write plan in side panel
5. Approval checkbox + Commit
6. Post-commit summary and session trace

## 9) Local Setup (Fresh Machine)

## Prerequisites
- Docker Desktop running
- Python 3.12
- `uv` installed

## Setup commands

```powershell
cd <repo-path>
Copy-Item .env.example .env
uv sync --all-groups
docker compose up -d postgres
uv run alembic upgrade head
uv run python -m app.seeds.seed_data
```

## Run app

```powershell
uv run uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Open:
- UI: `http://127.0.0.1:8000/ui/login`
- Swagger: `http://127.0.0.1:8000/docs`
- ReDoc: `http://127.0.0.1:8000/redoc`

## 10) Environment Variables

Defined in `.env.example`.

### Database
- `DATABASE_URL`
- `TEST_DATABASE_URL`
- `POSTGRES_USER`
- `POSTGRES_PASSWORD`
- `POSTGRES_DB`
- `POSTGRES_PORT`

### Azure OpenAI
- `AZURE_OPENAI_API_KEY`
- `AZURE_OPENAI_BASE_URL`
- `AZURE_OPENAI_MODEL`
- `AZURE_OPENAI_API_VERSION` (optional)
- `AZURE_OPENAI_TIMEOUT_SECONDS`
- `UI_ORCHESTRATION_TIMEOUT_SECONDS`

Expected base URL format:
```text
https://YOUR-RESOURCE-NAME.openai.azure.com/openai/v1/
```

### Local UI auth
- `LOCAL_UI_USERNAME`
- `LOCAL_UI_PASSWORD`
- `UI_SESSION_SECRET`
- `DEBUG_UI`

## 11) API Surface

### Health
- `GET /health`

### Intake (structured)
- `POST /intake/analyze`
- `POST /intake/clarify`
- `POST /intake/preview`
- `POST /intake/commit`

### Intake (natural-language)
- `POST /intake/nl`

### UI routes
- `GET/POST /ui/login`
- `GET/POST /ui/logout`
- `GET /ui`
- `GET /ui/new-session`
- `POST /ui/analyze`
- `POST /ui/clarify`
- `POST /ui/commit`
- `GET /ui/sessions`
- `GET /ui/sessions/{session_id}`

Example requests: [example-api-calls.md](example-api-calls.md)

## 12) UI Behavior Notes

- Chat thread reflects interpretation, warnings, clarifications, and status updates.
- Right inspector panel shows extracted payload, normalized payload, rules, blockers, and grouped DB change preview.
- Commit button stays disabled unless:
  - deterministic flow marks commit as allowed,
  - required clarifications are resolved,
  - approval checkbox is checked.

### Loading/timeout behavior
- UI shows a thinking overlay during action submits.
- Overlay has fail-safe auto-hide protection.
- Orchestration/extraction calls use timeout settings to avoid indefinite hangs.
- Friendly error panel is shown for recoverable failures.

## 13) Testing and Quality Gates

Run full tests:

```powershell
uv run pytest
```

Run focused suites:

```powershell
uv run pytest app/tests/test_phase2_decision_service.py
uv run pytest app/tests/test_phase3_intake_api.py
uv run pytest app/tests/test_phase4_nl_orchestration.py
uv run pytest app/tests/test_phase6_ui_review_flow.py
```

What tests verify:
- schema + migrations
- seed integrity
- deterministic rules/defaults
- clarification lifecycle
- preview read-only guarantees
- approval-gated commit behavior
- rollback safety on commit failure
- NL extraction/orchestration contract behavior

## 14) DB Review/Reporting Assets

If you need to share DB state with reviewers, use the export package under `output/`.

Generated package includes:
- table counts
- columns
- constraints
- indexes
- foreign keys
- full CSV per table
- SQL report queries
- consolidated Excel workbook

## 15) Operational Notes

- `.env` contains secrets/local settings and must not be committed.
- Startup validates Azure OpenAI config. Missing values will fail app startup.
- `GET /` is intentionally not mapped; UI entrypoint is `/ui/login`.
- `GET /favicon.ico` may return 404 unless a favicon is added.

## 16) Additional Documentation

- [team-handoff.md](team-handoff.md)
- [architecture.md](architecture.md)
- [schema.md](schema.md)
- [seed-data.md](seed-data.md)
- [example-api-calls.md](example-api-calls.md)
- [troubleshooting.md](troubleshooting.md)
