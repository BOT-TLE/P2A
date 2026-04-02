"""Database engine and session helpers."""

from collections.abc import Generator

from sqlmodel import Session, create_engine

from app.core.config import get_settings


def build_engine(database_url: str, *, echo: bool = False):
    """Build a SQLModel engine with sensible defaults for local use."""

    return create_engine(database_url, echo=echo, pool_pre_ping=True)


_settings = get_settings()
engine = build_engine(_settings.database_url, echo=_settings.sqlalchemy_echo)


def get_session() -> Generator[Session, None, None]:
    """Yield a transactional session."""

    with Session(engine) as session:
        yield session
