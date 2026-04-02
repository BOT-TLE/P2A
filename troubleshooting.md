# Troubleshooting

## PostgreSQL Connection Errors

Symptom:
- `connection refused`
- `could not translate host name`

Checks:
1. Start PostgreSQL container:
```powershell
docker compose up -d postgres
```
2. Verify container health:
```powershell
docker compose ps
```
3. Confirm `DATABASE_URL` / `TEST_DATABASE_URL` in `.env` match `docker-compose.yml` port (default `5433`).

## Alembic Migration Fails

Symptom:
- `Can't locate revision`
- migration apply errors

Checks:
1. Ensure dependencies are installed:
```powershell
uv sync --all-groups
```
2. Apply from project root:
```powershell
uv run alembic upgrade head
```
3. If local schema is out of sync, reset local DB and rerun migrations + seed.

## Seed Script Fails

Symptom:
- FK errors or duplicate constraint issues during seed

Checks:
1. Confirm migrations are applied first.
2. Run seed using uv:
```powershell
uv run python -m app.seeds.seed_data
```
3. Ensure `.env` points to the intended local DB.

## API Startup Fails With Azure Config Error

Symptom:
- `Missing required Azure OpenAI environment variables`
- base URL format validation errors

Checks:
1. Set required variables in `.env`:
   - `AZURE_OPENAI_API_KEY`
   - `AZURE_OPENAI_BASE_URL`
   - `AZURE_OPENAI_MODEL`
2. Use expected base URL format:
```text
https://YOUR-RESOURCE-NAME.openai.azure.com/openai/v1/
```
3. Keep real secrets in `.env` only. Never put them in `.env.example`.

## Tests Fail Because Database Is In Use

Symptom:
- drop/create test database errors

Checks:
1. Close other local tools connected to the same test DB.
2. Re-run tests:
```powershell
uv run pytest
```
3. If needed, restart PostgreSQL container:
```powershell
docker compose restart postgres
```

## Deterministic Decision Mismatch

Symptom:
- expected default/clarification not returned

Checks:
1. Confirm seed data is loaded.
2. Inspect `grade_policies`, `elective_groups`, and `stream_subject_templates` rows.
3. Re-run targeted suites:
```powershell
uv run pytest -m integration
uv run pytest -m e2e
```
