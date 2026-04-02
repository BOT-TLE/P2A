# Architecture Overview

This project is a local-first, backend-only enrollment service built for deterministic decisioning and safe transactional writes.

## Design Principles
- Deterministic business decisions live in backend services, not prompts.
- The LLM layer is orchestration-only and never writes to the database.
- All enrollment writes are committed inside a single database transaction.
- PostgreSQL is the system of record for reference, policy, transactional, and audit/session data.

## Runtime Layers

1. API Layer (`app/api`)
- Structured intake endpoints:
  - `POST /intake/analyze`
  - `POST /intake/clarify`
  - `POST /intake/commit`
- Natural-language endpoint:
  - `POST /intake/nl`

2. Orchestration Layer (`app/llm`)
- `InstructorExtractionService`: schema-first extraction (`StudentIntakeExtraction`).
- `NaturalLanguageOrchestrator`: PydanticAI agent that calls typed internal tools.
- This layer can only call service methods. It does not import ORM write operations directly.

3. Deterministic Decision Layer (`app/services`)
- `EnrollmentDecisionService`: normalization + policy evaluation orchestration.
- `PolicyAdapter` interface enables pluggable backends (`python`, `jsonlogic`, `opa`).
- `PythonPolicyAdapter` currently executes seeded policy deterministically.

4. Transaction Layer (`app/services/intake_workflow_service.py`)
- Persists `intake_sessions` and `clarification_items`.
- Applies analyze/clarify/commit flow.
- Commit path:
  - upsert student
  - upsert enrollment for academic year
  - replace enrollment subjects deterministically
  - update audit/session state
- Any commit error triggers rollback, preventing partial writes.

5. Persistence Layer (`app/models`, `alembic`)
- SQLModel models grouped by:
  - reference
  - policy
  - transactional
  - audit/session
- Alembic manages schema migrations.

## Why LLM Never Writes Directly To DB

Allowing direct LLM writes would make correctness and auditability non-deterministic. This design prevents that by keeping write authority in typed service methods only.

Benefits:
- transactional safety and rollback guarantees
- stable policy enforcement
- reproducible QA outcomes
- clearer compliance and audit trails

## Rule Ownership Boundaries

- Database (`reference` + `policy` tables):
  - canonical reference entities (grades, streams, subjects, elective groups)
  - policy configuration data (grade policies, rule definitions/targets)
- Service layer:
  - hard validation and decision semantics
  - required-field checks
  - default application rules
  - clarification generation
- Policy adapter:
  - execution strategy abstraction (Python now, JSON Logic/OPA later)
  - adapter returns backend-agnostic `PolicyEvaluationResult`

## Future CRM Generalization

The same pattern can support CRM domains by swapping domain tables/schemas while preserving orchestration shape:
- extraction schema per domain entity
- deterministic policy adapter for domain-specific rules
- transactional commit service per aggregate root
- audit/session trail for every intake/update flow

This keeps AI orchestration reusable while business constraints stay deterministic and testable per domain.
