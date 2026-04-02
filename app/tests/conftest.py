"""Pytest fixtures for PostgreSQL-backed integration tests."""

import os
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from psycopg import sql
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlmodel import Session, create_engine, select

# Ensure startup config validation has placeholder Azure values during tests.
os.environ.setdefault("AZURE_OPENAI_API_KEY", "test-api-key")
os.environ.setdefault(
    "AZURE_OPENAI_BASE_URL",
    "https://test-resource.openai.azure.com/openai/v1/",
)
os.environ.setdefault("AZURE_OPENAI_MODEL", "test-deployment")
os.environ.setdefault("LOCAL_UI_USERNAME", "admin")
os.environ.setdefault("LOCAL_UI_PASSWORD", "admin123")
os.environ.setdefault("UI_SESSION_SECRET", "test-ui-session-secret")

from app.core.config import get_settings
from app.db.session import get_session
from app.db.base import metadata
from app.main import app
from app.models.reference import AcademicYear, ElectiveGroup, Stream
from app.seeds.seed_data import seed_database


def _to_psycopg_dsn(url: URL) -> str:
    """Convert SQLAlchemy URL to psycopg-compatible DSN."""

    return url.render_as_string(hide_password=False).replace("postgresql+psycopg", "postgresql")


@pytest.fixture(scope="session")
def migrated_database_url() -> str:
    """Create a disposable test database and run Alembic migrations."""

    settings = get_settings()
    base_url = make_url(settings.test_database_url)
    test_db_name = f"{base_url.database}_{uuid4().hex[:8]}"
    admin_url = base_url.set(database="postgres")
    runtime_url = base_url.set(database=test_db_name)

    admin_dsn = _to_psycopg_dsn(admin_url)

    with psycopg.connect(admin_dsn, autocommit=True) as connection:
        connection.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(test_db_name)))
        connection.execute(sql.SQL("CREATE DATABASE {}" ).format(sql.Identifier(test_db_name)))

    root_dir = Path(__file__).resolve().parents[2]
    alembic_cfg = Config(str(root_dir / "alembic.ini"))
    os.environ["ALEMBIC_DATABASE_URL"] = runtime_url.render_as_string(hide_password=False)
    command.upgrade(alembic_cfg, "head")

    yield runtime_url.render_as_string(hide_password=False)

    with psycopg.connect(admin_dsn, autocommit=True) as connection:
        connection.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s",
            (test_db_name,),
        )
        connection.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(test_db_name)))

    os.environ.pop("ALEMBIC_DATABASE_URL", None)


@pytest.fixture(scope="session")
def test_engine(migrated_database_url: str):
    """Return SQLModel engine bound to the migrated test database."""

    return create_engine(migrated_database_url, pool_pre_ping=True)


@pytest.fixture(autouse=True)
def clear_database(test_engine) -> None:
    """Clear all tables before each test for deterministic behavior."""

    table_names = ", ".join(f'"{table.name}"' for table in reversed(metadata.sorted_tables))
    if table_names:
        with test_engine.begin() as connection:
            connection.execute(text(f"TRUNCATE TABLE {table_names} RESTART IDENTITY CASCADE"))


@pytest.fixture
def db_session(test_engine) -> Session:
    """Yield a SQLModel session for each test."""

    with Session(test_engine) as session:
        yield session


@pytest.fixture
def seeded_session(db_session: Session) -> Session:
    """Seed baseline data before running test assertions."""

    seed_database(db_session)
    return db_session


@dataclass(frozen=True)
class SeededReferenceData:
    """Common seeded reference records used across integration tests."""

    active_academic_year_code: str
    language_elective_group_code: str
    stream_codes: tuple[str, ...]


@pytest.fixture
def seeded_reference_data(seeded_session: Session) -> SeededReferenceData:
    """Expose key seeded reference codes for stable test assertions."""

    active_year = seeded_session.exec(
        select(AcademicYear.code).where(AcademicYear.is_active.is_(True))
    ).one()
    language_group = seeded_session.exec(
        select(ElectiveGroup.group_code).where(ElectiveGroup.group_code == "LANGUAGE_9_10")
    ).one()
    stream_codes = tuple(
        seeded_session.exec(select(Stream.stream_code).order_by(Stream.stream_code)).all()
    )

    return SeededReferenceData(
        active_academic_year_code=active_year,
        language_elective_group_code=language_group,
        stream_codes=stream_codes,
    )


@pytest.fixture
def api_client(test_engine, seeded_session):
    """Create API test client with database dependency override."""

    def _override_get_session():
        with Session(test_engine) as session:
            yield session

    app.dependency_overrides[get_session] = _override_get_session
    with TestClient(app) as client:
        yield client
    app.dependency_overrides.clear()
