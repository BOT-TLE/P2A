"""Shared SQLModel metadata registration for migrations."""

from sqlmodel import SQLModel

# Import all model modules so SQLModel metadata is fully populated.
from app.models import audit, policy, reference, transactional  # noqa: F401

metadata = SQLModel.metadata
