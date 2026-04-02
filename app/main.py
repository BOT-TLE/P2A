"""FastAPI application entrypoint for local development."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from app.api.router import api_router
from app.core.config import get_settings

settings = get_settings()
app = FastAPI(title=settings.app_name)
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.ui_session_secret,
    same_site="lax",
    https_only=False,
)
app.include_router(api_router)
app.mount(
    "/static",
    StaticFiles(directory=str(Path(__file__).resolve().parent / "static")),
    name="static",
)


@app.on_event("startup")
def validate_startup_configuration() -> None:
    """Fail fast when required Azure OpenAI configuration is missing."""

    get_settings().validate_azure_openai_config()
