"""Opt-in Step-5 gateway. Local runtime settings only, no catalog refresh."""
from misaka.ai.api.openai_completions_lazy import openAICompletionsApi
from misaka.ai.auth.helpers import envApiKeyAuth
from misaka.ai.auth.types import ProviderAuth
from misaka.ai.models import CreateProviderOptions, Provider, createProvider
from misaka.ai.types import Model, ModelCost, OpenAICompletionsCompat

PROVIDER = "step5-air"
URL = "https://co.air-outer.com/v1"
ENV = "STEP_5_API"
MODEL = "step-5"


def check_endpoint(model: Model) -> None:
    if model.provider != PROVIDER or model.baseUrl.rstrip("/") != URL or model.id != MODEL:
        raise ValueError("Step-5 requires the configured gateway and model.")


def step5_provider() -> Provider:
    # Conservative local caps. The route has no verified price table. The
    # desk displays measured tokens and leaves money to the provider invoice.
    model = Model(
        id=MODEL, name="Step-5", api="openai-completions", provider=PROVIDER, baseUrl=URL,
        input=["text"], reasoning=True, contextWindow=65536, maxTokens=8192,
        cost=ModelCost(input=0, output=0, cacheRead=0, cacheWrite=0),
        compat=OpenAICompletionsCompat(supportsStore=False, supportsDeveloperRole=False,
                                      supportsReasoningEffort=True, maxTokensField="max_tokens"),
    )
    return createProvider(CreateProviderOptions(
        id=PROVIDER, name="Step-5 · Air Outer", baseUrl=URL,
        auth=ProviderAuth(apiKey=envApiKeyAuth("Step-5", [ENV])),
        models=[model], api=openAICompletionsApi(),
    ))
