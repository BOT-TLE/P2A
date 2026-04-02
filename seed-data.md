# Seed Data Guide

Seed logic lives in `app/seeds/seed_data.py` and is idempotent.

Run:

```powershell
uv run python -m app.seeds.seed_data
```

## Seeded Reference Data

### Grade Levels
- Grades `1` through `12`
- Display names: `Class 1` ... `Class 12`

### Academic Year
- Active year: `2026-2027`
- Start date: `2026-04-01`
- End date: `2027-03-31`

### Streams
- `PCM`
- `PCMB`
- `COMMERCE`
- `HUMANITIES`

### Subjects
- Core subjects:
  - `ENGLISH`, `HINDI`, `MATHEMATICS`, `SCIENCE`, `SOCIAL_STUDIES`
  - `PHYSICS`, `CHEMISTRY`, `BIOLOGY`, `COMPUTER_SCIENCE`
  - `ACCOUNTANCY`, `ECONOMICS`, `BUSINESS_STUDIES`
  - `HISTORY`, `POLITICAL_SCIENCE`
- Elective subjects:
  - `FRENCH`, `SANSKRIT`

### Elective Group
- Group code: `LANGUAGE_9_10`
- Grade range: `9-10`
- Required: `true`
- Allowed subjects: `FRENCH`, `SANSKRIT`
- Default elective: none

### Stream Subject Templates
- Mandatory templates are seeded for grades `11` and `12` for each stream:
  - `PCM`: English, Physics, Chemistry, Mathematics, Computer Science
  - `PCMB`: English, Physics, Chemistry, Mathematics, Biology
  - `COMMERCE`: English, Accountancy, Economics, Business Studies, Mathematics
  - `HUMANITIES`: English, History, Political Science, Economics, Hindi

## Seeded Policy Data

### Grade Policies
- Grades `1-5`:
  - `pen_required = false`
  - default writing instrument = `PENCIL`
- Grades `6-10`:
  - `pen_required = true`
  - default writing instrument = `PEN`
- Grades `9-10`:
  - `language_elective_required = true`
  - linked to `LANGUAGE_9_10`
- Grades `11-12`:
  - `stream_required = true`
  - default writing instrument = `PEN`

### Rule Definitions (Placeholders)
- `GRADE_PEN_REQUIREMENT`
- `GRADE_STREAM_REQUIREMENT`
- `GRADE_LANGUAGE_ELECTIVE`

### Rule Targets
- Grade target mappings are seeded for applicable grades.
- Language elective rule also targets the elective group code `LANGUAGE_9_10`.

## Notes
- Seed functions use upsert-style behavior to keep local reloads deterministic.
- Seed data is intended for local QA and deterministic test execution.
