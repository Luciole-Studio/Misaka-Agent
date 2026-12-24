"""Google AI Ultra provider (catalog refreshed from Pi v1.11.0)."""

from __future__ import annotations

from misaka.ai.api.google_generative_ai_lazy import googleGenerativeAIApi
from misaka.ai.auth.helpers import envApiKeyAuth
from misaka.ai.auth.types import ProviderAuth
from misaka.ai.models import CreateProviderOptions, Provider, createProvider
from misaka.ai.providers.google_ai_ultra_models import GOOGLE_AI_ULTRA_MODELS


def googleAIUltraProvider() -> Provider:
    return createProvider(
        CreateProviderOptions(
            id="google-ai-ultra",
            name="Google AI Ultra",
            baseUrl="https://generativelanguage.googleapis.com/v1beta",
            auth=ProviderAuth(apiKey=envApiKeyAuth("Google AI Ultra API key", ["GEMINI_API_KEY"])),
            models=list(GOOGLE_AI_ULTRA_MODELS.values()),
            api=googleGenerativeAIApi(),
        )
    )


__all__ = ["googleAIUltraProvider"]
