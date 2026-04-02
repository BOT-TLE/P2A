# Student Enrollment Backend (Local-First)

Backend service for deterministic student enrollment decisions and transaction-safe commits.

Current scope includes:
- relational schema + migrations + seeded baseline data
- deterministic decision engine with clarification generation
- intake session APIs (`analyze`, `clarify`, `commit`)
- write-plan preview API (`preview`)
- natural-language orchestration (Instructor + PydanticAI) with strict write safety boundaries
- local review UI with login, clarification handling, preview, and approval-gated commit
- pytest suites for unit, integration, and end-to-end QA

## Documentation Index
- [architecture.md](architecture.md)
- [schema.md](schema.md)
- [seed-data.md](seed-data.md)
- [example-api-calls.md](example-api-calls.md)
- [troubleshooting.md](troubleshooting.md)

## Guardrails
- LLM/orchestration code never writes directly to the database.
- All writes go through typed service methods and a single transaction boundary.
- Business rules are deterministic in service/policy layers, not hidden in prompts.
- PostgreSQL is the source of truth.

## Tech Stack
- Python 3.12
- FastAPI
- SQLModel
- Alembic
- PostgreSQL
- pytest
- uv

## Local Runbook (Clean Checkout)

1. Create `.env` from placeholders:
```powershell
Copy-Item .env.example .env
```

2. Install dependencies and create `.venv`:
```powershell
uv sync --all-groups
```

3. Start local PostgreSQL:
```powershell
docker compose up -d postgres
```

4. Run migrations:
```powershell
uv run alembic upgrade head
```

5. Seed baseline data:
```powershell
uv run python -m app.seeds.seed_data
```

6. Run full test suite:
```powershell
uv run pytest
```

7. Start API:
```powershell
uv run uvicorn app.main:app --reload
```

8. Open browser UI:
```text
http://127.0.0.1:8000/ui/login
```

## First-Time Team Setup Notes

- If `uv` is not recognized in terminal, install uv first and reopen terminal:
```powershell
pip install uv
```
- If Postgres container is not reachable on `5433`, check container health:
```powershell
docker compose ps
docker compose logs postgres
```
- If DB errors appear after schema changes, re-run migrations:
```powershell
uv run alembic upgrade head
```
- If UI styles look stale after pull/update, do a hard refresh (`Ctrl + F5`).
- `.env` is local-only and must not be committed. Use `.env.example` as the source template.

## Test Commands

Run all tests:
```powershell
uv run pytest
```

Run by suite marker:
```powershell
uv run pytest -m unit
uv run pytest -m integration
uv run pytest -m e2e
```

## Migration Commands

```powershell
uv run alembic revision --autogenerate -m "describe change"
uv run alembic upgrade head
uv run alembic downgrade -1
```

## API Endpoints

```text
GET  /health
POST /intake/analyze
POST /intake/clarify
POST /intake/commit
POST /intake/preview
POST /intake/nl
```

See request/response examples in [example-api-calls.md](example-api-calls.md).

## Phase 7 - Chat-Style Local Review UI

The local UI is redesigned into a chat-like review experience with a structured side panel while keeping the same safe backend architecture.

### Local UI Routes
```text
GET/POST /ui/login
GET/POST /ui/logout
GET      /ui
GET      /ui/new-session
POST     /ui/analyze
POST     /ui/clarify
POST     /ui/commit
GET      /ui/sessions
GET      /ui/sessions/{session_id}
```

### Local UI Credentials (env vars)
Set in `.env`:
```text
LOCAL_UI_USERNAME
LOCAL_UI_PASSWORD
UI_SESSION_SECRET
DEBUG_UI
```

Sample placeholder defaults in `.env.example`:
```text
LOCAL_UI_USERNAME=admin
LOCAL_UI_PASSWORD=admin123
UI_SESSION_SECRET=change-me-local-ui-session-secret
DEBUG_UI=false
```

### Login Flow
1. Open `/ui/login`.
2. Enter local username/password from env.
3. After success, browser is redirected to the chat dashboard at `/ui`.
4. `/ui/*` routes redirect to `/ui/login` when unauthenticated.

### Chat Workflow
- User prompt is submitted in the bottom composer.
- Assistant thread messages show interpretation, warnings, and clarification requests.
- Clarifications are answered inline in chat cards.
- Follow-up prompts are treated conversationally for the active session (for example, replying with "PCM" or "French" can satisfy pending clarifications).
- For grade 11/12, stream + stream-elective constraints are deterministic:
  - generic `SCIENCE` prompts trigger stream clarification (`PCM` / `PCMB`),
  - once stream is known, one configured stream elective is required where policy templates define optional subjects.
- Side panel shows extracted/normalized data, rules, warnings, and grouped write-plan diffs.
- Approval control is in the side panel and stays disabled until commit is eligible.

### Preview vs Commit Safety
- Analyze and clarify actions are preview-only for business tables.
- During preview, **no business-table writes** occur (`students`, `enrollments`, `enrollment_subjects` remain unchanged).
- Commit executes only after explicit approval checkbox + deterministic eligibility.
- Final writes still go through deterministic transactional backend services in one transaction.

### Safety Note
The UI is local-only and intended for testing/review. It is not production auth.
LLM/orchestration layers still never write directly to DB.

### Swagger /docs Availability
- Swagger UI remains available at `/docs` for API testing.
- ReDoc remains available at `/redoc`.
- `/ui` is the human-friendly review interface.

## Azure OpenAI Environment Variables

Required for app startup when NL orchestration endpoint is enabled:

```text
AZURE_OPENAI_API_KEY
AZURE_OPENAI_BASE_URL   # must end with /openai/v1/
AZURE_OPENAI_MODEL
AZURE_OPENAI_API_VERSION (optional)
```

Expected base URL format:

```text
https://YOUR-RESOURCE-NAME.openai.azure.com/openai/v1/
```

Keep secrets in `.env` only. `.env.example` must contain placeholders.

## Local QA Checklist
- PostgreSQL container is running and reachable.
- Alembic upgrade succeeds on a fresh database.
- Seed script completes without errors.
- `uv run pytest` passes.
- `/intake/analyze -> /intake/clarify -> /intake/commit` flow works for grade 10 elective scenario.
- Grade 11 commit is blocked when stream is missing.
- NL request path returns deterministic clarifications when extraction is ambiguous.

## Sharing This Project

Recommended approach: share via GitHub, and let the receiver recreate DB state using migrations + seeds.

### Option A (Recommended) - Share Code + Reproducible Seeded Data

1. Ensure secrets are not tracked:
```powershell
Get-Content .gitignore
```
Expected to include `.env`, `.venv`, caches.

2. Keep `.env.example` with placeholders only. Do not share `.env`.

3. Commit and push:
```powershell
git add .
git commit -m "Student intake backend and local review UI"
git push
```

If this is not yet a git repo:
```powershell
git init
git add .
git commit -m "Initial student intake backend"
git branch -M main
git remote add origin <your-repo-url>
git push -u origin main
```

4. Receiver setup from clean checkout:
```powershell
Copy-Item .env.example .env
uv sync --all-groups
docker compose up -d postgres
uv run alembic upgrade head
uv run python -m app.seeds.seed_data
uv run uvicorn app.main:app --reload
```

### Option B - Share Code + Your Current Local Database Data

Use this only if reviewer needs your exact current data state (sessions, records, etc.).

1. Export DB dump from running local Postgres container:
```powershell
docker exec student_enrollment_postgres sh -c "pg_dump -U postgres -d student_enrollment -Fc -f /tmp/student_enrollment.dump"
docker cp student_enrollment_postgres:/tmp/student_enrollment.dump .\student_enrollment.dump
```

2. Share:
- repository (recommended: GitHub), and
- `student_enrollment.dump` as a separate artifact.

3. Receiver restore flow:
```powershell
Copy-Item .env.example .env
uv sync --all-groups
docker compose up -d postgres
uv run alembic upgrade head
docker cp .\student_enrollment.dump student_enrollment_postgres:/tmp/student_enrollment.dump
docker exec student_enrollment_postgres sh -c "pg_restore -U postgres -d student_enrollment --clean --if-exists /tmp/student_enrollment.dump"
uv run uvicorn app.main:app --reload
```

### What Not To Share
- `.env` with real keys/passwords
- `.venv`
- `__pycache__`, `.pytest_cache`, local build/cache artifacts
- local OS/editor junk files
