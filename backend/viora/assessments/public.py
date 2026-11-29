"""Public domain interface for official classroom assessments."""

from fastapi import APIRouter
from sqlalchemy.orm import Session

from ..security import TransactionalAccess
from .repository import SqlAssessmentDirectory
from .router import build_assessments_router


def register_models() -> None:
    """Load SQLAlchemy models for official assessments."""
    from . import models as _models  # noqa: F401


def assessment_directory(session: Session) -> SqlAssessmentDirectory:
    return SqlAssessmentDirectory(session)


def router(access: TransactionalAccess) -> APIRouter:
    return build_assessments_router(access)
