"""Hermes auxiliary completions on MISAKA's native model/provider API.

No agent session, prompt flattening, or turn-budget shim: max_tokens limits output.
The calling session supplies its registry, including custom providers and OAuth.
"""
from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import math
import re
import sys
import time
import uuid
from contextlib import contextmanager
from types import ModuleType, SimpleNamespace

from misaka.ai.utils.diagnostics import ProviderCallbackError
from misaka.config import current_config
from misaka.utils._abort_signal import AnyAbortSignal
from misaka.utils.async_lifecycle import run_in_thread
from misaka.utils.values import read_field

from . import capacity, config_bridge, execution, summary_budget, summary_observation

_REGISTRY = contextvars.ContextVar("lcm_model_registry", default=None)
_MODEL = contextvars.ContextVar("lcm_model", default=None)
_SESSION = contextvars.ContextVar("lcm_auxiliary_session", default=None)
_CWD = contextvars.ContextVar('lcm_auxiliary_cwd', default=None)
_IN_RUNTIME = contextvars.ContextVar("lcm_host_runtime", default=False)
_MANAGED = contextvars.ContextVar("lcm_managed", default=False)
logger = logging.getLogger(__name__)


class _StopLocalCallback(BaseException):
    """Bypass Hermes' broad Exception handlers until the active host regains control."""

    def __init__(self, error: ProviderCallbackError):
        self.error = error
        super().__init__("Local provider callback failed")


@contextmanager
def runtime(ctx):
    from .ingest import session_id

    registry_token = _REGISTRY.set(read_field(ctx, "modelRegistry"))
    model_token = _MODEL.set(read_field(ctx, "model"))
    session_token = _SESSION.set(session_id(ctx) or None)
    cwd_token = _CWD.set(read_field(ctx, 'cwd'))
    runtime_token = _IN_RUNTIME.set(True)
    managed_token = _MANAGED.set(bool(read_field(ctx, "lcm_managed", False)))
    try:
        route = tuple(read_field(_MODEL.get(), field) for field in ("provider", "id", "api", "baseUrl", "compat"))
        with summary_budget.reuse_scope((_SESSION.get(), _CWD.get(), route)):
            yield
    except _StopLocalCallback as stopped:
        raise stopped.error from stopped.error.cause
    finally:
        _MANAGED.reset(managed_token)
        _IN_RUNTIME.reset(runtime_token)
        _SESSION.reset(session_token)
        _CWD.reset(cwd_token)
        _MODEL.reset(model_token)
        _REGISTRY.reset(registry_token)


def _stored(registry, provider):
    """The provider's stored credential record as the registry's auth.json store last loaded it, without I/O: the
    synchronous paths here cannot await the store's ``read``."""
    from misaka.core.auth_storage import _coerce_storage_object

    return _coerce_storage_object(registry.authStorage.readState.data).get(provider)


def usage_dict(usage) -> dict:
    """Preserve the host's separate input, output and cache counters."""
    inp, out, read, write = (int(read_field(usage, key, 0) or 0)
                             for key in ("input", "output", "cacheRead", "cacheWrite"))
    prompt = inp + read + write
    return {"prompt_tokens": prompt, "input_tokens": inp, "completion_tokens": out,
            "output_tokens": out, "cache_read_tokens": read, "cache_write_tokens": write,
            "total_tokens": int(read_field(usage, "totalTokens", 0) or 0) or prompt + out}


def get_provider(name):
    """Native provider identity for Hermes' provider-plus-endpoint rule."""
    from misaka.ai.compat import getProviders

    registry = _REGISTRY.get()
    from .profiles import get_provider_profile
    profile = get_provider_profile(name)
    if profile is not None and profile.auth_type == 'external_process':
        return profile.name
    names = {item.provider for item in registry.getAll()} if registry is not None else getProviders()
    if registry is not None:
        from .profiles import native_provider
        name = native_provider(name, registry)
    return name if name in names else None


def _expand_direct_api_alias(provider, base_url):
    return provider, base_url


def _unwrap_moa_provider(provider, model):
    raise ValueError("Hermes MoA presets are not native auxiliary routes; select a registered provider/model")


def _model_route(model, registry):
    from misaka.ai.compat import getProviders

    from ..vendor.model_routing import parse_lcm_model_override

    custom = {item.provider for item in registry.getAll()} - set(getProviders())
    return parse_lcm_model_override(model, provider_resolver=lambda name: name == "cerebras" or name in custom)


def _route(model: str, provider: str, registry, main_runtime, *, defer_nous=False) -> tuple[str, str]:
    model = "" if model.lower() == "auto" else model
    provider = "" if provider.lower() == "auto" else provider
    route = _model_route(model, registry)
    selected = _MODEL.get()
    from .profiles import native_provider
    explicit_provider = native_provider(provider or route.provider, registry) if provider or route.provider else ''
    provider = explicit_provider or main_runtime.get("provider") or read_field(selected, "provider")
    model = route.model
    if not model and explicit_provider:
        if provider == 'nous' and defer_nous:
            return provider, ''
        from ..native.auxiliary_policy import _API_KEY_PROVIDER_AUX_MODELS_FALLBACK
        from .profiles import get_provider_profile
        profile = get_provider_profile(provider)
        candidates = [item for item in registry.getAll() if item.provider == provider]
        if profile is not None and profile.auth_type == 'external_process':
            model = main_runtime.get('model') or read_field(selected, 'id')
            if not model:
                raise ValueError(f'Select an auxiliary model for {provider}')
            return provider, model
        model = ((profile.resolve_aux_model() or profile.default_aux_model) if profile is not None else '') or _API_KEY_PROVIDER_AUX_MODELS_FALLBACK.get(provider)
        if not model:
            if len(candidates) != 1:
                raise ValueError(f"Select an auxiliary model for provider {provider!r} in settings.json")
            model = candidates[0].id
    model = model or main_runtime.get("model") or read_field(selected, "id")
    if not provider or not model:
        cfg = current_config()
        provider, model = provider or cfg["provider"], model or cfg["default_model"]
    return provider, model


def resolve_model(provider, model, registry):
    from misaka.ai.types import Model
    from misaka.core.model_resolver import resolveCliModel

    from .profiles import get_provider_profile
    profile = get_provider_profile(provider)
    if profile is not None and profile.auth_type == 'external_process':
        return Model(id=model, name=model, provider=provider, api='openai-completions',
            baseUrl=profile.base_url, reasoning=False, input=['text'], contextWindow=128000,
            maxTokens=4096, cost={'input': 0, 'output': 0, 'cacheRead': 0, 'cacheWrite': 0})
    if not model:
        candidate = next((item for item in registry.getAll() if item.provider == provider), None)
        if candidate is None:
            raise RuntimeError(f'No native model registered for {provider}')
        return candidate
    resolved = resolveCliModel({'cliProvider': provider, 'cliModel': model, 'modelRuntime': registry.modelRuntime})
    if resolved.model is None:
        raise RuntimeError(resolved.error or f'Unknown auxiliary model: {provider}/{model}')
    return resolved.model


class _UnavailableClient(RuntimeError):
    """Native route/auth establishment failed before any model request."""


async def _complete(messages, model, provider, temperature, max_tokens, timeout, *, task,
                    main_runtime, base_url, api_key, api_mode, route_info, latency_info, started,
                    extra_body=None, reasoning_config=None, extra_headers=None, recovery=True, attempts=None):
    from misaka.ai.auth.resolve import AuthResolutionOverrides
    from misaka.ai.session_resources import cleanupSessionResources
    from misaka.ai.types import Context, SimpleStreamOptions, UserMessage
    from misaka.core.model_registry import ModelRegistry
    from misaka.core.model_runtime import ModelRuntime
    from misaka.utils._abort_signal import wait_for_abort
    from misaka.utils.js import AbortController

    from ..native import auxiliary_options, auxiliary_policy
    from . import routing

    execution.check_cancelled()
    decision = summary_budget.current() if task == "compression" else None
    attempts = attempts or summary_observation.current_attempts()
    registry = _REGISTRY.get() or ModelRegistry(await ModelRuntime.create())
    system, turns = [], []
    for message in messages or []:
        role = message.get("role", "user")
        content = message.get("content", "")
        if role == "system":
            if not isinstance(content, str):
                raise TypeError("Auxiliary system content must be text")
            system.append(content)
        elif role == "user":
            turns.append(UserMessage(content=content, timestamp=int(time.time() * 1000)))
        else:
            raise ValueError(f"Unexpected LCM auxiliary message role: {role}")
    context = Context(systemPrompt="\n\n".join(system), messages=turns, tools=[])
    from .auxiliary import provider_error, recover
    task_body = {}
    if not _MANAGED.get():
        task_body = auxiliary_options._get_task_extra_body(task)
        task_body.update(extra_body or {})
    reasoning = reasoning_config if reasoning_config is not None else task_body.pop('reasoning', None)
    level = None
    if isinstance(reasoning, dict) and reasoning.get('enabled') is not False:
        level = reasoning.get('effort') or 'medium'

    async def call_candidate(candidate, candidate_model, label):
        deadline = candidate.timeout or auxiliary_options._fallback_entry_timeout(task, label) or timeout
        return await _complete(messages, candidate_model, candidate.provider, temperature,
            max_tokens, deadline, task=task, main_runtime=main_runtime,
            base_url=candidate.base_url, api_key=candidate.api_key, api_mode=candidate.api_mode,
            route_info=route_info, latency_info=latency_info, started=started,
            extra_body=task_body, reasoning_config=reasoning, extra_headers=extra_headers,
            recovery=False, attempts=attempts)

    selected = None

    async def unavailable(error):
        from ..native.auxiliary_fallback import _try_configured_fallback_chain
        execution.check_cancelled()
        if recovery and task and route_provider not in {'auto', '', None}:
            with routing.scope(registry, main_runtime, provider,
                               base_url or read_field(selected, 'baseUrl', ''), {'apiKey': api_key}) as route_state:
                while True:
                    candidate, candidate_model, label = _try_configured_fallback_chain(
                        task, route_provider, reason='provider unavailable')
                    if candidate is None:
                        break
                    try:
                        return await call_candidate(candidate, candidate_model, label)
                    except _UnavailableClient:
                        route_state.unavailable.add(candidate.selection_key)
        if recovery:
            raise error
        raise _UnavailableClient(str(error)) from error

    if _MANAGED.get():
        pinned = _MODEL.get()
        if not pinned or task != "compression":
            raise ValueError("Managed studies allow only the current model for context compression.")
        # Global auxiliary routes and fallbacks do not inherit this run's grants.
        recovery = False
        provider, model = pinned.provider, pinned.id
        base_url, api_key, configured_mode = pinned.baseUrl, None, None
        main_runtime = {}
        api_mode = extra_headers = None
    elif recovery:
        override = _model_route(model, registry)
        provider, model, base_url, api_key, configured_mode = auxiliary_policy._resolve_task_provider_model(
            task, provider or override.provider, override.model or None, base_url, api_key)
    else:
        override = _model_route(model, registry)
        provider, model, configured_mode = provider or override.provider, override.model or None, api_mode
    if provider == "custom" and not _MANAGED.get():
        config = auxiliary_policy._get_auxiliary_task_config(task)
        named = str(config.get("provider") or "")
        candidates = [item for item in registry.getAll() if (not model or item.id == model)
                      and (item.provider == named if named not in {"", "auto", "custom"}
                           else item.baseUrl.rstrip("/") == str(base_url).rstrip("/"))]
        names = {item.provider for item in candidates}
        if len(names) != 1:
            raise ValueError("Custom auxiliary endpoint must identify a registered native provider/model")
        provider = names.pop()
    route_provider = provider or "auto"
    api_mode = api_mode or configured_mode
    model = str(model or "")
    try:
        if _MANAGED.get():
            selected = pinned
        else:
            provider, model = _route(model, provider, registry, main_runtime, defer_nous=True)
            if route_provider != 'auto':
                route_provider = provider
            selected = resolve_model(provider, model, registry)
    except RuntimeError as error:
        return await unavailable(error)
    from .profiles import get_provider_profile
    profile = get_provider_profile(provider)
    external = profile is not None and profile.auth_type == 'external_process'
    if model and (selected.provider, selected.id) == (main_runtime.get("provider"), main_runtime.get("model")):
        base_url = base_url or main_runtime.get("base_url")
        api_mode = api_mode or main_runtime.get("api_mode")
        if not base_url or base_url == main_runtime.get("base_url"):
            api_key = api_key or main_runtime.get("api_key")
    controller = AbortController()
    signal = AnyAbortSignal(controller.signal, execution.current_signal())
    request = asyncio.current_task()

    async def abort_request():
        await wait_for_abort(execution.current_signal())
        controller.abort()
        request.cancel()

    aborting = asyncio.create_task(abort_request()) if execution.current_signal() is not None else None
    try:
        auth_started = time.monotonic()
        from .pool import Pool
        pool = None if external else Pool.configured(registry, selected.provider)
        pooled_entry = None

        def issuing_credential():
            stored = (_stored(registry, pooled_entry.id if pooled_entry else selected.provider)
                      if not api_key and hasattr(registry, 'authStorage') else None)
            return {**(stored or {}), 'access': auth.get('apiKey') or (stored or {}).get('access', '')}

        try:
            async with asyncio.timeout(timeout):
                if external:
                    auth = {'ok': True, 'apiKey': selected.provider}
                elif pool is not None and not api_key:
                    pooled_entry, auth = await pool.acquire(selected, signal=signal)
                elif (not api_key and hasattr(registry, 'isUsingOAuth') and registry.isUsingOAuth(selected)):
                    single = Pool(registry, selected.provider, [selected.provider], 'fill_first')
                    auth = await single.auth(selected, SimpleNamespace(id=selected.provider), signal=signal)
                else:
                    auth = await registry.getApiKeyAndHeaders(
                        selected, AuthResolutionOverrides(apiKey=api_key or None, signal=signal))
                execution.check_cancelled()
                if not auth["ok"]:
                    raise RuntimeError(auth["error"])
                if not model:
                    from .nous import account_scope
                    with account_scope(issuing_credential()):
                        _, recommended = await run_in_thread(_route, '', provider, registry, main_runtime)
                    selected = resolve_model(provider, recommended, registry)
        except Exception as error:  # noqa: BLE001 - native client establishment may fail in any auth resolver
            return await unavailable(error)
        if selected.provider == 'nous' and not api_mode:
            from ..native.auxiliary_nous import nous_api_mode
            api_mode = nous_api_mode(selected.id)
        if api_mode and api_mode != "auto":
            native_api = {"chat_completions": "openai-completions",
                          "anthropic_messages": "anthropic-messages",
                          "codex_responses": (selected.api if selected.api in {
                              'openai-responses', 'azure-openai-responses', 'openai-codex-responses'}
                              else 'openai-codex-responses' if provider == 'openai-codex'
                              else 'openai-responses')}.get(api_mode, api_mode)
            selected = selected.model_copy(update={"api": native_api})
        original_endpoint = selected.baseUrl
        endpoint = base_url or auth.get("baseUrl")
        if endpoint:
            selected = selected.model_copy(update={"baseUrl": endpoint})
        remaining = timeout - (time.monotonic() - auth_started)
        cache_id = str(uuid.uuid4())
        if route_info is not None:
            route_info.update(provider=selected.provider, model=selected.id)

        async def primary(*, temperature, max_tokens, extra_body=None):
            nonlocal remaining
            execution.check_cancelled()
            budget, remaining = remaining, timeout
            streamed = not external and (
                latency_info is not None or selected.api in {'anthropic-messages', 'openai-codex-responses'}
                or _kimi_code_endpoint(selected.baseUrl)
            )
            hard_budget = auxiliary_options._aux_stream_total_ceiling(budget) if streamed else budget
            if decision:
                hard_budget = min(hard_budget, decision.remaining())
                max_tokens = decision.remaining_output(max_tokens)
                if hard_budget <= 0 or (max_tokens is not None and max_tokens <= 0):
                    raise TimeoutError("Summary decision budget exhausted")
            idle = min(60.0, budget, hard_budget) if streamed else None
            with summary_observation.model_attempt(
                attempts, task, selected, timeout, hard_budget, idle,
                fallback=not recovery and not _MANAGED.get(), session_id=_SESSION.get(),
            ) as timing:
                try:
                    reply = await dispatch(temperature, max_tokens, extra_body, hard_budget, idle, timing)
                except (Exception, asyncio.CancelledError) as error:
                    if decision and (timing.partial_content or timing.partial_response is not None
                                     or isinstance(error, (TimeoutError, asyncio.CancelledError))):
                        decision.charge(timing.partial_response, timing.output_limit or max_tokens)
                    raise
                if decision:
                    decision.charge(reply, max_tokens)
                    decision.paid_in_dispatch = True
                return reply

        async def dispatch(temperature, max_tokens, extra_body, hard_budget, idle, timing):
            if external:
                from .acp import complete
                async with asyncio.timeout(hard_budget) as timing.total:
                    return await complete(messages=messages, model=selected.id, timeout=hard_budget,
                        cwd=_CWD.get(), signal=signal, temperature=temperature, max_tokens=max_tokens)
            attempt = AbortController()
            attempt_signal = AnyAbortSignal(attempt.signal, signal)
            request_id = str(uuid.uuid4())
            failed = False
            stream = None
            fixed = auxiliary_options._fixed_temperature_for_model(selected.id, selected.baseUrl)
            if (fixed is auxiliary_options.OMIT_TEMPERATURE or auxiliary_options._forbids_sampling_params(selected.id)
                    or _profile_omits_temperature(selected.provider)):
                temperature = None
            elif fixed is not None:
                temperature = fixed
            from . import catalog
            with catalog.route(selected, auth):
                projection = (auxiliary_options._project_provider_profile(
                    selected.provider, selected.provider, selected.id, selected.baseUrl, reasoning)
                    if selected.api == 'openai-completions' else None)
            from ..native.opencode_affinity import opencode_session_headers
            headers = {**(auth.get('headers') or {}),
                       **(projection.top_level.get('extra_headers', {}) if projection else {}),
                       **opencode_session_headers(selected.provider, selected.baseUrl, _SESSION.get()),
                       **(extra_headers or {})}
            wire_model, wire_key = selected, auth.get('apiKey')
            if selected.api == 'anthropic-messages':
                from ..native.anthropic_endpoints import _requires_bearer_auth
                wire_model = selected.model_copy(update={'baseUrl': re.sub(r'/v1/?$', '', selected.baseUrl.rstrip('/'))})
                if wire_key and (selected.provider == 'nous' or _requires_bearer_auth(selected.baseUrl)):
                    headers['Authorization'] = f'Bearer {wire_key}'
                    wire_key = None
            try:
                async with asyncio.timeout(hard_budget) as timing.total:
                    def on_response(_response, _model):
                        if latency_info is not None:
                            latency_info.setdefault("time_to_first_progress_ms", _elapsed_ms(started))

                    chat_reasoning = (decision is not None and selected.api == "openai-completions"
                                      and read_field(selected, "reasoning", False))
                    deepseek = (chat_reasoning and
                                read_field(read_field(selected, "compat"), "thinkingFormat") == "deepseek")
                    off_map = read_field(read_field(selected, "thinkingLevelMap"), "off")
                    effort = level
                    if (deepseek or (chat_reasoning and off_map == "none")) and reasoning is None:
                        effort = None if decision.thinking == "off" else decision.thinking

                    def on_payload(payload, wire_model):
                        from misaka.core.platform import metering
                        if max_tokens is None and not metering.metered():
                            _omit_default_output_limit(payload, wire_model)
                        native_cap = summary_budget.output_cap(payload)
                        if wire_model.api in _RESPONSES_APIS:
                            _responses_cache(payload, wire_model, main_runtime, cache_id,
                                             system_prompt=context.systemPrompt)
                        body = dict(extra_body or {})
                        sent_by_pi = _KIMI_REASONING_CONTROLS & payload.keys()
                        if selected.provider == 'nous' and selected.api == 'anthropic-messages':
                            body = {**profile.build_extra_body(), **body}
                        if projection is not None:
                            payload.update({key: value for key, value in projection.top_level.items()
                                            if key != 'extra_headers'})
                            body = auxiliary_options._merge_aux_extra_body(body, projection, reasoning, wire_model.provider)
                        payload.update(body)
                        summary_budget.preserve_cap(payload, native_cap, max_tokens)
                        _one_kimi_reasoning_control(payload, wire_model, sent_by_pi)
                        if decision:
                            summary_budget.check_payload(payload, wire_model, max_tokens, deepseek, timing)
                        return payload

                    options = SimpleStreamOptions(
                        maxTokens=max_tokens, temperature=temperature, reasoning=effort,
                        timeoutMs=max(1, int((hard_budget if decision else timeout) * 1000)),
                        apiKey=wire_key, headers=headers or None, env=auth.get("env"),
                        cacheRetention="none", sessionId=request_id, signal=attempt_signal, maxRetries=0,
                        transport="sse",
                        onResponse=on_response if latency_info is not None else None,
                        onPayload=on_payload,
                    )
                    if latency_info is not None:
                        latency_info.setdefault("provider_dispatch_ms", _elapsed_ms(started))
                    stream = _provider_stream(registry, wire_model, context, options)
                    if idle is not None:
                        iterator = stream.__aiter__()
                        loop = asyncio.get_running_loop()
                        progress_deadline = loop.time() + idle
                        saw_content = False
                        while True:
                            try:
                                async with asyncio.timeout_at(progress_deadline) as timing.idle:
                                    event = await anext(iterator)
                            except StopAsyncIteration:
                                break
                            except TimeoutError as error:
                                note = 'stream stalled: no new output' if saw_content else 'no-progress timeout'
                                raise TimeoutError(f'Auxiliary {note} within {idle:.1f}s') from error
                            kind = read_field(event, 'type', '')
                            substantive = (kind in {'text_delta', 'thinking_delta', 'toolcall_delta'}
                                           and bool(read_field(event, 'delta'))) or kind == 'toolcall_start'
                            if substantive:
                                saw_content = timing.partial_content = True
                                progress_deadline = loop.time() + idle
                                on_response(None, selected)
                    response = await stream.result()
                    if (read_field(read_field(response, "usage"), "output") or read_field(response, "content")):
                        timing.partial_response = response
                    execution.check_cancelled()
                    if response.stopReason == "aborted":
                        timing.status = "aborted"
                        raise asyncio.CancelledError(response.errorMessage or "Auxiliary request aborted")
                    if response.stopReason == "error":
                        cause = getattr(stream, "error_cause", None)
                        if cause is not None:
                            error = provider_error(cause)
                            if error is cause:
                                raise cause
                            raise error from cause
                        raise RuntimeError(response.errorMessage or "Auxiliary request failed")
                    if response.stopReason == "length":
                        timing.status = "length"
                    return _response(response)
            except Exception as error:
                failed = True
                normalized = provider_error(error)
                if normalized is error:
                    raise
                raise normalized from error
            except BaseException:
                failed = True
                raise
            finally:
                attempt.abort()
                try:
                    try:
                        if stream is not None and hasattr(stream, 'settled'):
                            await stream.settled()
                    finally:
                        cleanupSessionResources(request_id)
                except Exception:
                    if not failed:
                        raise
                    logger.warning("Auxiliary resource cleanup failed after request failure", exc_info=True)

        async def refresh():
            nonlocal auth, selected
            from .pool import runtime_key
            if pool is not None and pooled_entry is not None:
                if pooled_entry.auth_type != 'oauth':
                    return False
                owner, entry = pool, pooled_entry
            else:
                if external or api_key or not hasattr(registry, 'authStorage') or not registry.isUsingOAuth(selected):
                    return False
                if not _stored(registry, selected.provider):
                    return False
                owner = Pool(registry, selected.provider, [selected.provider], 'fill_first')
                entry = SimpleNamespace(id=selected.provider)
            try:
                async with asyncio.timeout(timeout):
                    refreshed = await owner.auth(selected, entry, signal=signal, rejected_key=runtime_key(auth))
                if not refreshed['ok']:
                    return False
                auth = refreshed
                selected = selected.model_copy(update={'baseUrl': base_url or auth.get('baseUrl') or original_endpoint})
                routing.update_auth(auth, selected.baseUrl)
                return True
            except Exception:
                execution.check_cancelled()
                logger.debug('Auxiliary OAuth refresh failed', exc_info=True)
                return False

        async def rotate(error):
            nonlocal auth, pooled_entry, selected
            from .pool import runtime_key
            try:
                async with asyncio.timeout(timeout):
                    entry, rotated = await pool.acquire(selected, failed_key=runtime_key(auth), error=error, signal=signal)
                pooled_entry, auth = entry, rotated
                selected = selected.model_copy(update={'baseUrl': base_url or auth.get('baseUrl') or original_endpoint})
                routing.update_auth(auth, selected.baseUrl)
                return True
            except Exception:
                execution.check_cancelled()
                logger.debug('Auxiliary credential rotation failed', exc_info=True)
                return False

        async def heal_model():
            nonlocal selected
            from ..native.auxiliary_nous import _refresh_nous_recommended_model
            from .nous import account_scope
            with account_scope(issuing_credential()):
                healed = await run_in_thread(_refresh_nous_recommended_model,
                    vision=task == 'vision', stale_model=selected.id)
            if not healed or healed == selected.id:
                return False
            selected = selected.model_copy(update={'id': healed, 'name': healed})
            if route_info is not None:
                route_info.update(provider=selected.provider, model=selected.id)
            return True

        async def paid_access():
            from .nous import account_info, credential_state
            state = credential_state(issuing_credential())
            try:
                info = await run_in_thread(account_info, state, force_fresh=True)
                return info.fresh and info.paid_service_access is True
            except Exception:
                logger.debug('Nous entitlement check failed', exc_info=True)
                return False

        async def fallback(error):
            from ..native import auxiliary_fallback as policy
            route = SimpleNamespace(client=SimpleNamespace(model=selected), task=task, tag='',
                resolved_provider=route_provider, final_model=selected.id,
                base_info=selected.baseUrl, main_runtime=main_runtime, route_info=route_info)

            async def perform(step):
                candidate, candidate_model, label = step.args
                try:
                    return await call_candidate(candidate, candidate_model, label)
                except ProviderCallbackError:
                    raise
                except Exception as candidate_error:
                    if not isinstance(candidate_error, _UnavailableClient) and not policy._is_auth_error(candidate_error):
                        raise
                    routing._mark_provider_unhealthy(candidate.provider, base_url=candidate.base_url)
                    return None

            return await policy._drive_ladder_async(policy._ladder_provider_fallback(error, route), perform)

        with routing.scope(registry, main_runtime, selected.provider, selected.baseUrl, auth):
            return await recover(primary, task=task, base_url=selected.baseUrl,
                temperature=temperature, max_tokens=max_tokens, extra_body=task_body,
                refresh=refresh, rotate=rotate if pool is not None and recovery else None,
                heal_model=heal_model if selected.provider == 'nous' and recovery else None,
                paid_access=paid_access if selected.provider == 'nous' and recovery else None,
                fallback=fallback if recovery else None, retries=recovery)
    finally:
        controller.abort()
        if aborting is not None:
            aborting.cancel()
            await asyncio.gather(aborting, return_exceptions=True)


def _provider_stream(registry, model, context, options):
    """Stream through the model's own provider with the auth resolved above. The runtime's
    ``streamSimple`` would resolve it again, and put back the key, headers and endpoint this
    module deliberately chose (a pooled account, header-only Bearer auth, the /v1 rewrite).

    A task's ``api_mode`` can put the model on an API its provider does not serve (a Z.AI
    model on its Anthropic endpoint): that one goes by the API it names, as before the runtime.
    """
    from misaka.ai.compat import streamSimple
    from misaka.ai.utils.transcript import normalizeContext

    provider = registry.getProvider(model.provider)
    catalog = registry.find(model.provider, model.id)
    if provider is None or (catalog is not None and catalog.api != model.api):
        return streamSimple(model, context, options)
    return provider.streamSimple(model, normalizeContext(context), options)


def _elapsed_ms(started):
    return max(0, int((time.monotonic() - started) * 1000))


_RESPONSES_APIS = {"openai-responses", "openai-codex-responses", "azure-openai-responses"}


def _responses_cache(payload, model, main_runtime, request_id, *, system_prompt=None):
    """Original cache policy, separate from Pi's per-request resource identity."""
    from ..native.responses_cache import (
        _cache_scope_from_session_id,
        _content_cache_key,
        _default_prompt_cache_retention_for_request,
    )
    from ..native.support import base_url_host_matches

    payload.pop("prompt_cache_key", None)
    instructions = system_prompt or payload.get("instructions") or "You are a helpful assistant."
    if not system_prompt and not payload.get("instructions"):
        payload["instructions"] = instructions
    excluded = any(base_url_host_matches(model.baseUrl, host)
                   for host in ("x.ai", "githubcopilot.com", "models.github.ai"))
    if not excluded:
        scope = _cache_scope_from_session_id(main_runtime.get("cache_scope")
            or main_runtime.get("session_id") or _SESSION.get() or request_id)
        key = _content_cache_key(instructions, payload.get("tools"), scope)
        if key:
            payload["prompt_cache_key"] = key
    retention = _default_prompt_cache_retention_for_request(model.id, model.baseUrl)
    if payload.get("prompt_cache_retention") is None:
        payload.pop("prompt_cache_retention", None)
        if retention:
            payload["prompt_cache_retention"] = retention


_KIMI_REASONING_CONTROLS = frozenset({'thinking', 'reasoning_effort'})


def _one_kimi_reasoning_control(payload, model, sent_by_pi):
    """Kimi rejects a request carrying both ``thinking`` and ``reasoning_effort`` (``KimiProfile``). Since pi 1.3.0
    kimi-coding is an openai-completions provider, so the profile's projection lands on pi's own request. pi's catalog
    compat knows which control each Kimi Code model takes (``reasoning_effort`` on the K3-style models, the
    ``thinking`` toggle on the deepseek-format one), so when the projection adds the other one, pi's stays.

    The catalog also knows which models always think (``thinkingLevelMap.off`` is null: every Kimi Code model). pi
    never sends those ``thinking: disabled``, so a projection of disabled reasoning is dropped rather than asking
    the model for something it cannot do."""
    from misaka.ai.models import getSupportedThinkingLevels

    from ..native.profile_kimi_coding import KimiProfile
    from .profiles import get_provider_profile
    if not isinstance(get_provider_profile(model.provider), KimiProfile):
        return
    if _KIMI_REASONING_CONTROLS <= payload.keys() and len(sent_by_pi) == 1:
        payload.pop(next(iter(_KIMI_REASONING_CONTROLS - sent_by_pi)))
    if ('thinking' not in sent_by_pi and payload.get('thinking') == {'type': 'disabled'}
            and 'off' not in getSupportedThinkingLevels(model)):
        payload.pop('thinking')


def _profile_omits_temperature(provider):
    """Hermes' provider profile says the server manages temperature (``fixed_temperature=OMIT_TEMPERATURE``: Kimi
    and Moonshot), as its main agent applies it. The auxiliary rule ``_is_kimi_model`` matches ``kimi-*`` names only,
    which missed Kimi Code's bare ``k3`` once pi 1.3.0 moved kimi-coding to openai-completions: that wire sends the
    temperature the Anthropic route used to drop with thinking on."""
    from ..native.provider_profile import OMIT_TEMPERATURE
    from .profiles import get_provider_profile
    return getattr(get_provider_profile(provider), 'fixed_temperature', None) is OMIT_TEMPERATURE


def _kimi_code_endpoint(base_url):
    """Hermes sends Kimi Code's auxiliary calls through its Anthropic client, which streams them under the idle
    window and the total ceiling (``_client_streams_internally``). pi 1.3.0 serves the same endpoint over
    openai-completions; the call keeps Hermes' streamed timing rather than falling back to one flat timeout."""
    from ..native.profile_kimi_coding import _is_confirmed_kimi_coding_url
    return _is_confirmed_kimi_coding_url((base_url or '').rstrip('/'))


def _omit_default_output_limit(payload, model):
    """An omitted Hermes output cap stays omitted on optional-cap transports.

    Pi's simple provider adds a model default. Use its existing final-payload
    hook instead of changing ordinary chat defaults. Anthropic requires a cap
    and, like Hermes' Messages adapter, keeps the native model ceiling.
    """
    if model.api in {'openai-completions', 'openai-responses', 'azure-openai-responses',
                     'openai-codex-responses', 'mistral-conversations'}:
        for key in ('max_tokens', 'max_completion_tokens', 'max_output_tokens'):
            payload.pop(key, None)
    return payload


def _response(response):
    """Keep Hermes' response contract; each consumer owns its acceptance policy.

    In particular ContextCompressor uses bounded reasoning fallback for empty
    content and rejects finish_reason=length. The LCM plugin deliberately does not
    use that fallback. Neither policy belongs in this shared transport adapter.
    """
    text, reasoning, tool_calls = [], [], []
    for block in response.content:
        kind = read_field(block, "type")
        if kind == "text":
            text.append(read_field(block, "text", ""))
        elif kind == "thinking" and not read_field(block, "redacted", False):
            reasoning.append(read_field(block, "thinking", ""))
        elif kind == "toolCall":
            tool_calls.append(SimpleNamespace(id=read_field(block, "id"), type="function",
                function=SimpleNamespace(name=read_field(block, "name"),
                    arguments=json.dumps(read_field(block, "arguments"), ensure_ascii=False))))
    return SimpleNamespace(
        id=response.responseId, model=response.responseModel or response.model, provider=response.provider,
        choices=[SimpleNamespace(
            finish_reason={"toolUse": "tool_calls"}.get(response.stopReason, response.stopReason),
            message=SimpleNamespace(content="".join(text), reasoning_content="\n\n".join(reasoning),
                                    tool_calls=tool_calls or None))],
        usage=SimpleNamespace(**usage_dict(response.usage)))


def call_llm(*, task="", messages=None, temperature=None, max_tokens=None, timeout=None,
             model="", provider="", main_runtime=None, base_url=None, api_key=None,
             api_mode=None, route_info=None, latency_info=None, extra_body=None,
             reasoning_config=None, extra_headers=None):
    from misaka.core.platform.session import run_coro

    from ..native.auxiliary_options import _acquire_sync_aux_semaphore
    from ..native.auxiliary_policy import _effective_aux_timeout

    with config_bridge.auxiliary_config():
        deadline = float(_effective_aux_timeout(task, timeout))
        if not math.isfinite(deadline) or deadline <= 0:
            raise ValueError("Auxiliary timeout must be finite and positive")
        if max_tokens is not None and int(max_tokens) <= 0:
            raise ValueError("Auxiliary output limit must be positive")
        started = time.monotonic()
        decision = summary_budget.current() if task == "compression" else None
        semaphore = _acquire_sync_aux_semaphore(task)
        if semaphore is not None:
            while not semaphore.acquire(timeout=min(0.05, max(0, decision.remaining())) if decision else 0.05):
                execution.check_cancelled()
                if decision and decision.remaining() <= 0:
                    raise TimeoutError("No summary capacity available before deadline")
        try:
            async def invoke():
                # Include auth, backoff and failover in the deadline. _complete still
                # owns cancellation and waits for the producer before returning.
                left = decision.remaining() if decision else None
                if left is not None and left <= 0:
                    raise TimeoutError("Summary deadline exhausted")
                async with asyncio.timeout(left):
                    return await _complete(messages, str(model or ""), str(provider or ""), temperature,
                        None if max_tokens is None else int(max_tokens), deadline, task=task,
                        main_runtime=dict(main_runtime or {}), base_url=base_url, api_key=api_key, api_mode=api_mode,
                        route_info=route_info, latency_info=latency_info, started=started,
                        extra_body=extra_body, reasoning_config=reasoning_config, extra_headers=extra_headers)
            return run_coro(invoke())
        except ProviderCallbackError as error:
            if decision and isinstance(error.cause, capacity.CapacityError):
                # The local validation rejected this source before transmission.
                # The deterministic path keeps the original available for expansion.
                decision.reached = True
                raise error.cause from error
            # The pinned summary policy retries ordinary exceptions and counts them
            # against model health. A local hook failure must stop the entire chain.
            if task == "compression" and _IN_RUNTIME.get():
                raise _StopLocalCallback(error) from error
            raise
        finally:
            if semaphore is not None:
                semaphore.release()
            if latency_info is not None:
                latency_info["summary_generation_ms"] = _elapsed_ms(started)


def install() -> None:
    if "agent.auxiliary_client" not in sys.modules:
        module = ModuleType("agent.auxiliary_client")
        module.call_llm = call_llm
        sys.modules["agent.auxiliary_client"] = module
        if "agent" in sys.modules:
            sys.modules["agent"].auxiliary_client = module
    _install_summary_policy()


def _install_summary_policy() -> None:
    """Native compression shares one deadline and output budget across model choices.

    Preserve the historical uncapped host shim for standalone vendor users. Expansion
    tools dispatch directly and retain their own caller-provided limits.
    """
    from ..vendor import escalation
    original = escalation._call_llm_for_summary
    if getattr(original, "misaka_no_output_limit", False):
        return

    def summarize(prompt, _max_tokens, **kwargs):
        return original(prompt, _max_tokens if escalation._active_decision.get() else None, **kwargs)

    summarize.misaka_no_output_limit = True
    escalation._call_llm_for_summary = summarize

    # These modules may have already imported the policy by name before host installation.
    policy = escalation.summarize_with_escalation
    observed = summary_observation.summary_result(policy, _StopLocalCallback)
    measured = summary_budget.bounded(observed, escalation._active_decision)
    escalation.summarize_with_escalation = measured
    for name in ("engine", "rollup_builder"):
        module = sys.modules.get(f"{escalation.__package__}.{name}")
        if getattr(module, "summarize_with_escalation", None) is policy:
            module.summarize_with_escalation = measured
