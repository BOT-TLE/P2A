"""Azure OpenAI provider layer for Instructor and PydanticAI integrations."""

from openai import AsyncOpenAI, OpenAI
from pydantic_ai.models.openai import OpenAIModel
from pydantic_ai.providers.openai import OpenAIProvider

from app.core.config import Settings, get_settings


class AzureOpenAIProvider:
    """Factory for Azure-backed OpenAI clients used by AI integrations."""

    def __init__(self, settings: Settings | None = None) -> None:
        """Initialize provider with validated runtime settings."""

        self.settings = settings or get_settings()
        self.settings.validate_azure_openai_config()

    @property
    def model_name(self) -> str:
        """Return configured deployment/model name."""

        assert self.settings.azure_openai_model is not None
        return self.settings.azure_openai_model

    def build_openai_client(self) -> OpenAI:
        """Build synchronous OpenAI client configured for Azure base URL path."""

        assert self.settings.azure_openai_api_key is not None
        assert self.settings.azure_openai_base_url is not None
        return OpenAI(
            api_key=self.settings.azure_openai_api_key,
            base_url=self.settings.azure_openai_base_url,
            timeout=self.settings.azure_openai_timeout_seconds,
        )

    def build_pydantic_ai_model(self) -> OpenAIModel:
        """Build PydanticAI model object using Azure-backed OpenAI provider."""

        assert self.settings.azure_openai_api_key is not None
        assert self.settings.azure_openai_base_url is not None

        provider = OpenAIProvider(
            openai_client=AsyncOpenAI(
                api_key=self.settings.azure_openai_api_key,
                base_url=self.settings.azure_openai_base_url,
                timeout=self.settings.azure_openai_timeout_seconds,
            ),
        )
        return OpenAIModel(self.model_name, provider=provider)
