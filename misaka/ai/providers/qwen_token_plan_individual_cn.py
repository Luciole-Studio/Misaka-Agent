"""Qwen Token Plan Individual (CN) provider (catalog refreshed from Pi v1.11.0)."""

from __future__ import annotations

from misaka.ai.api.openai_completions_lazy import openAICompletionsApi
from misaka.ai.auth.helpers import envApiKeyAuth
from misaka.ai.auth.types import ProviderAuth
from misaka.ai.models import CreateProviderOptions, Provider, createProvider
from misaka.ai.providers.qwen_token_plan_individual_cn_models import (
    QWEN_TOKEN_PLAN_INDIVIDUAL_CN_MODELS,
)


def qwenTokenPlanIndividualCnProvider() -> Provider:
    return createProvider(
        CreateProviderOptions(
            id="qwen-token-plan-individual-cn",
            name="Qwen Token Plan Individual (CN)",
            baseUrl="https://token-plan.maas.qianwenaiapi.com/compatible-mode/v1",
            auth=ProviderAuth(
                apiKey=envApiKeyAuth("Qwen Token Plan Individual (CN) API key", ["QWEN_TOKEN_PLAN_API_KEY"])
            ),
            models=list(QWEN_TOKEN_PLAN_INDIVIDUAL_CN_MODELS.values()),
            api=openAICompletionsApi(),
        )
    )


__all__ = ["qwenTokenPlanIndividualCnProvider"]
