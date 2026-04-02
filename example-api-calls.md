# Example API Calls

Base URL:

```text
http://127.0.0.1:8000
```

## 1) Analyze Structured Intake

```bash
curl -X POST "http://127.0.0.1:8000/intake/analyze" \
  -H "Content-Type: application/json" \
  -d '{
    "student_name": "Chirayu",
    "grade": 10,
    "academic_year_code": "2026-2027",
    "writing_instrument": null,
    "stream_code": null,
    "elective_choices": []
  }'
```

Expected behavior:
- Returns `session_id`
- `commit_allowed` is `false`
- clarification for `elective_choices` is returned

## 2) Clarify Session

Replace `<SESSION_ID>` with the returned session id.

```bash
curl -X POST "http://127.0.0.1:8000/intake/clarify" \
  -H "Content-Type: application/json" \
  -d '{
    "session_id": "<SESSION_ID>",
    "answers": {
      "elective_choices": "FRENCH"
    }
  }'
```

Expected behavior:
- Clarification is resolved
- `commit_allowed` becomes `true`

## 3) Commit Session

```bash
curl -X POST "http://127.0.0.1:8000/intake/commit" \
  -H "Content-Type: application/json" \
  -d '{
    "session_id": "<SESSION_ID>"
  }'
```

Expected behavior:
- `committed: true`
- returns `student_id`, `enrollment_id`, and final `subject_ids`

## 4) Natural-Language Intake (Phase 4+)

```bash
curl -X POST "http://127.0.0.1:8000/intake/nl" \
  -H "Content-Type: application/json" \
  -d '{
    "prompt": "Ravi is in class 6",
    "auto_commit": false
  }'
```

Expected behavior:
- extraction + deterministic analyze run
- returns clarification items if needed
- commit only happens when `auto_commit=true` and analysis allows commit

## 5) Health Check

```bash
curl "http://127.0.0.1:8000/health"
```
