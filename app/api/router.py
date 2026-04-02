"""FastAPI router composition."""

from fastapi import APIRouter

from app.api.health import router as health_router
from app.api.intake import router as intake_router
from app.api.natural_language import router as natural_language_router
from app.ui.router import router as ui_router

api_router = APIRouter()
api_router.include_router(health_router)
api_router.include_router(intake_router)
api_router.include_router(natural_language_router)
api_router.include_router(ui_router)
