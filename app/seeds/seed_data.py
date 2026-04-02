"""Deterministic seed data loader for Phase 1 baseline records."""

from datetime import date

from sqlmodel import Session, select

from app.core.config import get_settings
from app.db.session import build_engine
from app.models.common import RuleTargetType, RuleType, SubjectCategory, WritingInstrument
from app.models.policy import GradePolicy, RuleDefinition, RuleTarget
from app.models.reference import (
    AcademicYear,
    ElectiveGroup,
    ElectiveGroupSubject,
    GradeLevel,
    Stream,
    StreamSubjectTemplate,
    Subject,
)


def _upsert_grade_levels(session: Session) -> None:
    """Insert or update grade levels 1 through 12."""

    for code in range(1, 13):
        model = session.get(GradeLevel, code)
        if model is None:
            model = GradeLevel(grade_code=code, display_name=f"Class {code}", sort_order=code)
            session.add(model)
        else:
            model.display_name = f"Class {code}"
            model.sort_order = code


def _upsert_academic_year(session: Session) -> None:
    """Insert or update an active academic year for local testing."""

    model = session.exec(
        select(AcademicYear).where(AcademicYear.code == "2026-2027")
    ).one_or_none()
    if model is None:
        model = AcademicYear(
            code="2026-2027",
            name="Academic Year 2026-2027",
            start_date=date(2026, 4, 1),
            end_date=date(2027, 3, 31),
            is_active=True,
        )
        session.add(model)
    else:
        model.name = "Academic Year 2026-2027"
        model.start_date = date(2026, 4, 1)
        model.end_date = date(2027, 3, 31)
        model.is_active = True


def _upsert_streams(session: Session) -> None:
    """Insert or update stream reference data."""

    payload = [
        ("PCM", "Physics, Chemistry, Mathematics"),
        ("PCMB", "Physics, Chemistry, Mathematics, Biology"),
        ("COMMERCE", "Commerce"),
        ("HUMANITIES", "Humanities"),
    ]

    for code, name in payload:
        model = session.exec(select(Stream).where(Stream.stream_code == code)).one_or_none()
        if model is None:
            model = Stream(stream_code=code, stream_name=name, is_active=True)
            session.add(model)
        else:
            model.stream_name = name
            model.is_active = True


def _upsert_subjects(session: Session) -> dict[str, Subject]:
    """Insert or update core and elective subjects."""

    payload = [
        ("ENGLISH", "English", SubjectCategory.CORE, True),
        ("HINDI", "Hindi", SubjectCategory.CORE, True),
        ("MATHEMATICS", "Mathematics", SubjectCategory.CORE, False),
        ("SCIENCE", "Science", SubjectCategory.CORE, False),
        ("SOCIAL_STUDIES", "Social Studies", SubjectCategory.CORE, False),
        ("PHYSICS", "Physics", SubjectCategory.CORE, False),
        ("CHEMISTRY", "Chemistry", SubjectCategory.CORE, False),
        ("BIOLOGY", "Biology", SubjectCategory.CORE, False),
        ("COMPUTER_SCIENCE", "Computer Science", SubjectCategory.CORE, False),
        ("ACCOUNTANCY", "Accountancy", SubjectCategory.CORE, False),
        ("ECONOMICS", "Economics", SubjectCategory.CORE, False),
        ("BUSINESS_STUDIES", "Business Studies", SubjectCategory.CORE, False),
        ("HISTORY", "History", SubjectCategory.CORE, False),
        ("POLITICAL_SCIENCE", "Political Science", SubjectCategory.CORE, False),
        ("FRENCH", "French", SubjectCategory.ELECTIVE, True),
        ("SANSKRIT", "Sanskrit", SubjectCategory.ELECTIVE, True),
    ]

    subjects: dict[str, Subject] = {}
    for code, name, category, is_language in payload:
        model = session.exec(select(Subject).where(Subject.subject_code == code)).one_or_none()
        if model is None:
            model = Subject(
                subject_code=code,
                subject_name=name,
                category=category,
                is_language=is_language,
                is_active=True,
            )
            session.add(model)
        else:
            model.subject_name = name
            model.category = category
            model.is_language = is_language
            model.is_active = True
        subjects[code] = model

    session.flush()

    refreshed: dict[str, Subject] = {}
    for code in subjects:
        refreshed[code] = session.exec(select(Subject).where(Subject.subject_code == code)).one()
    return refreshed


def _upsert_elective_groups(session: Session, subjects: dict[str, Subject]) -> ElectiveGroup:
    """Insert or update the grade 9-10 language elective group."""

    group = session.exec(
        select(ElectiveGroup).where(ElectiveGroup.group_code == "LANGUAGE_9_10")
    ).one_or_none()
    if group is None:
        group = ElectiveGroup(
            group_code="LANGUAGE_9_10",
            group_name="Grade 9-10 Language Elective",
            grade_min=9,
            grade_max=10,
            is_required=True,
            allow_default=False,
            default_subject_id=None,
            description="One language elective must be selected",
        )
        session.add(group)
    else:
        group.group_name = "Grade 9-10 Language Elective"
        group.grade_min = 9
        group.grade_max = 10
        group.is_required = True
        group.allow_default = False
        group.default_subject_id = None
        group.description = "One language elective must be selected"

    session.flush()

    for order, subject_code in enumerate(("FRENCH", "SANSKRIT"), start=1):
        subject = subjects[subject_code]
        mapping = session.exec(
            select(ElectiveGroupSubject).where(
                ElectiveGroupSubject.elective_group_id == group.id,
                ElectiveGroupSubject.subject_id == subject.id,
            )
        ).one_or_none()
        if mapping is None:
            mapping = ElectiveGroupSubject(
                elective_group_id=group.id,
                subject_id=subject.id,
                sort_order=order,
            )
            session.add(mapping)
        else:
            mapping.sort_order = order

    return group


def _upsert_stream_subject_templates(session: Session, subjects: dict[str, Subject]) -> None:
    """Insert or update stream subject templates for grades 11 and 12."""

    stream_subjects: dict[str, dict[str, tuple[str, ...]]] = {
        "PCM": {
            "mandatory": ("ENGLISH", "PHYSICS", "CHEMISTRY", "MATHEMATICS"),
            "optional": ("COMPUTER_SCIENCE", "BIOLOGY"),
        },
        "PCMB": {
            "mandatory": ("ENGLISH", "PHYSICS", "CHEMISTRY", "MATHEMATICS", "BIOLOGY"),
            "optional": ("COMPUTER_SCIENCE",),
        },
        "COMMERCE": {
            "mandatory": ("ENGLISH", "ACCOUNTANCY", "ECONOMICS", "BUSINESS_STUDIES"),
            "optional": ("MATHEMATICS",),
        },
        "HUMANITIES": {
            "mandatory": ("ENGLISH", "HISTORY", "POLITICAL_SCIENCE"),
            "optional": ("ECONOMICS", "HINDI"),
        },
    }

    streams = {
        stream.stream_code: stream
        for stream in session.exec(select(Stream)).all()
        if stream.stream_code in stream_subjects
    }

    for stream_code, stream_payload in stream_subjects.items():
        stream = streams[stream_code]
        for grade_code in (11, 12):
            for subject_code in stream_payload["mandatory"]:
                subject = subjects[subject_code]
                template = session.exec(
                    select(StreamSubjectTemplate).where(
                        StreamSubjectTemplate.stream_id == stream.id,
                        StreamSubjectTemplate.subject_id == subject.id,
                        StreamSubjectTemplate.grade_code == grade_code,
                    )
                ).one_or_none()
                if template is None:
                    template = StreamSubjectTemplate(
                        stream_id=stream.id,
                        subject_id=subject.id,
                        grade_code=grade_code,
                        is_mandatory=True,
                    )
                    session.add(template)
                else:
                    template.is_mandatory = True

            for subject_code in stream_payload["optional"]:
                subject = subjects[subject_code]
                template = session.exec(
                    select(StreamSubjectTemplate).where(
                        StreamSubjectTemplate.stream_id == stream.id,
                        StreamSubjectTemplate.subject_id == subject.id,
                        StreamSubjectTemplate.grade_code == grade_code,
                    )
                ).one_or_none()
                if template is None:
                    template = StreamSubjectTemplate(
                        stream_id=stream.id,
                        subject_id=subject.id,
                        grade_code=grade_code,
                        is_mandatory=False,
                    )
                    session.add(template)
                else:
                    template.is_mandatory = False


def _upsert_grade_policies(session: Session, language_group: ElectiveGroup) -> None:
    """Insert or update deterministic policy rows for grades 1-12."""

    for grade_code in range(1, 13):
        grade_policy = session.exec(
            select(GradePolicy).where(GradePolicy.grade_code == grade_code)
        ).one_or_none()

        pen_required = grade_code >= 6
        stream_required = grade_code in (11, 12)
        language_elective_required = grade_code in (9, 10)
        default_instrument = (
            WritingInstrument.PEN if grade_code >= 6 else WritingInstrument.PENCIL
        )

        if grade_policy is None:
            grade_policy = GradePolicy(
                grade_code=grade_code,
                pen_required=pen_required,
                stream_required=stream_required,
                language_elective_required=language_elective_required,
                language_elective_group_id=(
                    language_group.id if language_elective_required else None
                ),
                default_writing_instrument=default_instrument,
            )
            session.add(grade_policy)
        else:
            grade_policy.pen_required = pen_required
            grade_policy.stream_required = stream_required
            grade_policy.language_elective_required = language_elective_required
            grade_policy.language_elective_group_id = (
                language_group.id if language_elective_required else None
            )
            grade_policy.default_writing_instrument = default_instrument


def _upsert_rule_definitions(session: Session) -> dict[str, RuleDefinition]:
    """Insert or update placeholder rule definitions for future phases."""

    payload = [
        (
            "GRADE_PEN_REQUIREMENT",
            "Pen Requirement By Grade",
            "Grades 6-12 require pen.",
            RuleType.POLICY_VALIDATION,
            10,
        ),
        (
            "GRADE_STREAM_REQUIREMENT",
            "Stream Requirement For Senior Grades",
            "Grades 11-12 require stream selection.",
            RuleType.POLICY_VALIDATION,
            20,
        ),
        (
            "GRADE_LANGUAGE_ELECTIVE",
            "Language Elective Requirement",
            "Grades 9-10 require one language elective choice.",
            RuleType.CLARIFICATION,
            30,
        ),
    ]

    rules: dict[str, RuleDefinition] = {}
    for rule_code, rule_name, description, rule_type, order in payload:
        rule = session.exec(
            select(RuleDefinition).where(RuleDefinition.rule_code == rule_code)
        ).one_or_none()
        if rule is None:
            rule = RuleDefinition(
                rule_code=rule_code,
                rule_name=rule_name,
                description=description,
                rule_type=rule_type,
                evaluation_order=order,
                is_active=True,
            )
            session.add(rule)
        else:
            rule.rule_name = rule_name
            rule.description = description
            rule.rule_type = rule_type
            rule.evaluation_order = order
            rule.is_active = True
        rules[rule_code] = rule

    session.flush()

    refreshed: dict[str, RuleDefinition] = {}
    for rule_code in rules:
        refreshed[rule_code] = session.exec(
            select(RuleDefinition).where(RuleDefinition.rule_code == rule_code)
        ).one()
    return refreshed


def _upsert_rule_targets(
    session: Session,
    rules: dict[str, RuleDefinition],
    language_group: ElectiveGroup,
) -> None:
    """Insert or update rule target mappings."""

    targets: list[tuple[RuleDefinition, RuleTargetType, str]] = []

    targets.extend(
        (rules["GRADE_PEN_REQUIREMENT"], RuleTargetType.GRADE_LEVEL, str(grade_code))
        for grade_code in range(6, 13)
    )
    targets.extend(
        (rules["GRADE_STREAM_REQUIREMENT"], RuleTargetType.GRADE_LEVEL, str(grade_code))
        for grade_code in (11, 12)
    )
    targets.extend(
        (rules["GRADE_LANGUAGE_ELECTIVE"], RuleTargetType.GRADE_LEVEL, str(grade_code))
        for grade_code in (9, 10)
    )
    targets.append(
        (
            rules["GRADE_LANGUAGE_ELECTIVE"],
            RuleTargetType.ELECTIVE_GROUP,
            language_group.group_code,
        )
    )

    for rule, target_type, target_key in targets:
        model = session.exec(
            select(RuleTarget).where(
                RuleTarget.rule_definition_id == rule.id,
                RuleTarget.target_type == target_type,
                RuleTarget.target_key == target_key,
            )
        ).one_or_none()
        if model is None:
            model = RuleTarget(
                rule_definition_id=rule.id,
                target_type=target_type,
                target_key=target_key,
            )
            session.add(model)


def seed_database(session: Session) -> None:
    """Load all Phase 1 seed data in one transaction."""

    _upsert_grade_levels(session)
    _upsert_academic_year(session)
    _upsert_streams(session)
    subjects = _upsert_subjects(session)
    language_group = _upsert_elective_groups(session, subjects)
    _upsert_stream_subject_templates(session, subjects)
    _upsert_grade_policies(session, language_group)
    rules = _upsert_rule_definitions(session)
    _upsert_rule_targets(session, rules, language_group)
    session.commit()


def seed_from_database_url(database_url: str) -> None:
    """Seed the database reachable at the provided URL."""

    engine = build_engine(database_url)
    with Session(engine) as session:
        seed_database(session)


def main() -> None:
    """CLI entrypoint for local seed execution."""

    settings = get_settings()
    seed_from_database_url(settings.database_url)


if __name__ == "__main__":
    main()
