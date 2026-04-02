# Schema Guide

The database is organized into four groups to keep reference data, policy data, transactional records, and audit traces separate.

## 1) Reference Data

### `academic_years`
- PK: `id` (UUID)
- Unique: `code`
- Purpose: academic year catalog (e.g. `2026-2027`)

### `grade_levels`
- PK: `grade_code` (int, 1-12)
- Unique: `display_name`, `sort_order`
- Purpose: grade master data

### `streams`
- PK: `id` (UUID)
- Unique: `stream_code`, `stream_name`
- Purpose: class 11-12 stream options (`PCM`, `PCMB`, `COMMERCE`, `HUMANITIES`)

### `subjects`
- PK: `id` (UUID)
- Unique: `subject_code`, `subject_name`
- Enum: `category` (`CORE`, `ELECTIVE`)
- Purpose: subject catalog

### `elective_groups`
- PK: `id` (UUID)
- Unique: `group_code`
- FK: `default_subject_id -> subjects.id` (nullable)
- Purpose: reusable elective option groups per grade range

### `elective_group_subjects`
- PK: `id` (UUID)
- FK: `elective_group_id -> elective_groups.id`
- FK: `subject_id -> subjects.id`
- Unique: (`elective_group_id`, `subject_id`)
- Purpose: allowed subject options for a group

### `stream_subject_templates`
- PK: `id` (UUID)
- FK: `stream_id -> streams.id`
- FK: `subject_id -> subjects.id`
- FK: `grade_code -> grade_levels.grade_code`
- Unique: (`stream_id`, `subject_id`, `grade_code`)
- Index: `ix_stream_subject_templates_stream_grade(stream_id, grade_code)`
- Purpose: mandatory subjects derived from stream + grade

## 2) Policy Data

### `grade_policies`
- PK: `id` (UUID)
- FK: `grade_code -> grade_levels.grade_code`
- FK: `language_elective_group_id -> elective_groups.id` (nullable)
- Unique: `grade_code`
- Enum: `default_writing_instrument` (`PENCIL`, `PEN`)
- Purpose: deterministic grade-level requirement flags and defaults

### `rule_definitions`
- PK: `id` (UUID)
- Unique: `rule_code`
- Enum: `rule_type` (`POLICY_VALIDATION`, `DERIVATION`, `CLARIFICATION`)
- Purpose: policy rule metadata

### `rule_targets`
- PK: `id` (UUID)
- FK: `rule_definition_id -> rule_definitions.id`
- Unique: (`rule_definition_id`, `target_type`, `target_key`)
- Enum: `target_type` (`GRADE_LEVEL`, `STREAM`, `ELECTIVE_GROUP`, `SUBJECT`)
- Purpose: map rules to grade/stream/group/subject targets

## 3) Transactional Data

### `students`
- PK: `id` (UUID)
- Index (unique): `ix_students_external_student_code(external_student_code)`
- Purpose: student master records

### `enrollments`
- PK: `id` (UUID)
- FK: `student_id -> students.id`
- FK: `academic_year_id -> academic_years.id`
- FK: `grade_code -> grade_levels.grade_code`
- FK: `stream_id -> streams.id` (nullable)
- Index (unique): `ix_enrollments_student_academic_year(student_id, academic_year_id)`
- Enum: `status` (`DRAFT`, `ACTIVE`, `WITHDRAWN`)
- Purpose: one enrollment per student per academic year

### `enrollment_subjects`
- PK: `id` (UUID)
- FK: `enrollment_id -> enrollments.id`
- FK: `subject_id -> subjects.id`
- Index (unique): `ix_enrollment_subjects_enrollment_subject(enrollment_id, subject_id)`
- Enum: `selection_type` (`CORE`, `ELECTIVE`, `DERIVED`)
- Purpose: final subject assignments for an enrollment

## 4) Audit / Session Data

### `intake_sessions`
- PK: `id` (UUID)
- Unique: `session_key`
- Index: `session_key`
- Enum: `status` (`OPEN`, `NEEDS_CLARIFICATION`, `COMPLETED`, `FAILED`)
- Purpose: trace intake request lifecycle and normalized/audit payloads

### `clarification_items`
- PK: `id` (UUID)
- FK: `intake_session_id -> intake_sessions.id`
- Enum: `status` (`PENDING`, `ANSWERED`, `SKIPPED`)
- JSONB: `allowed_options`, `default_value`, `answered_value`
- Purpose: structured clarification prompts and answer tracking

## Core Relationships (ERD Summary)
- `students 1---* enrollments`
- `academic_years 1---* enrollments`
- `enrollments 1---* enrollment_subjects`
- `subjects 1---* enrollment_subjects`
- `elective_groups 1---* elective_group_subjects`
- `subjects 1---* elective_group_subjects`
- `streams 1---* stream_subject_templates`
- `subjects 1---* stream_subject_templates`
- `grade_levels 1---* grade_policies`
- `rule_definitions 1---* rule_targets`
- `intake_sessions 1---* clarification_items`
