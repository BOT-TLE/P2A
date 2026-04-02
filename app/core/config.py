"""Application configuration loaded from environment variables."""

from functools import lru_cache
from urllib.parse import urlparse

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings for the student enrollment backend."""

    app_name: str = "Student Enrollment Service"
    environment: str = "local"
    database_url: str = "postgresql+psycopg://postgres:postgres@localhost:5433/student_enrollment"
    test_database_url: str = (
        "postgresql+psycopg://postgres:postgres@localhost:5433/student_enrollment_test"
    )
    sqlalchemy_echo: bool = False
    azure_openai_api_key: str | None = None
    azure_openai_base_url: str | None = None
    azure_openai_model: str | None = None
    azure_openai_api_version: str | None = None
    azure_openai_timeout_seconds: float = 30.0
    ui_orchestration_timeout_seconds: float = 45.0
    local_ui_username: str = "admin"
    local_ui_password: str = "admin123"
    ui_session_secret: str = "local-ui-session-secret-change-me"
    debug_ui: bool = False

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    def validate_azure_openai_config(self) -> None:
        """Validate Azure OpenAI configuration required for NL orchestration."""

        required_fields = {
            "AZURE_OPENAI_API_KEY": self.azure_openai_api_key,
            "AZURE_OPENAI_BASE_URL": self.azure_openai_base_url,
            "AZURE_OPENAI_MODEL": self.azure_openai_model,
        }
        missing = [field for field, value in required_fields.items() if not value]
        if missing:
            missing_fields = ", ".join(sorted(missing))
            raise ValueError(
                "Missing required Azure OpenAI environment variables: "
                f"{missing_fields}. Configure them in local environment or .env."
            )

        assert self.azure_openai_base_url is not None  # narrowed by required_fields check
        parsed = urlparse(self.azure_openai_base_url)
        if parsed.scheme != "https":
            raise ValueError(
                "AZURE_OPENAI_BASE_URL must use https and should look like "
                "'https://<resource>.openai.azure.com/openai/v1/'."
            )
        if not self.azure_openai_base_url.rstrip("/").endswith("/openai/v1"):
            raise ValueError(
                "AZURE_OPENAI_BASE_URL must end with '/openai/v1/' for this integration path."
            )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return a cached settings object."""

    return Settings()
