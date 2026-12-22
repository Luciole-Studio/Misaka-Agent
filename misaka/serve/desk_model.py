"""One explicit, non-tool model turn. Never inherit a chat or auto-retry a charge."""
from __future__ import annotations

import asyncio
import time
from contextvars import ContextVar

from starlette.exceptions import HTTPException

from misaka.core import generation
from misaka.core.model_controls import capability
from misaka.core.research.drafts import StreamText
from misaka.core.setup_actions import inspect_setup
from misaka.utils.values import read_field

# One task-local sink per admitted attempt. Non-writing stages never publish their text.
manuscript_sink = ContextVar("manuscript_sink", default=None)


async def _receive(stream):
    sink = manuscript_sink.get()
    if sink and hasattr(stream, "__aiter__"):
        buffer = StreamText()
        try:
            async for event in stream:
                if read_field(event, "type") == "text_delta":
                    text = buffer.add(read_field(event, "delta"))
                    if text is not None:
                        await asyncio.to_thread(sink, text)
        finally:
            text = buffer.flush()
            if text is not None:
                await asyncio.to_thread(sink, text)
    return await asyncio.shield(stream.result())


class Unsent(RuntimeError):
    """The adapter failed before it submitted a request or invoked a transport."""


class ConflictingReceipt(RuntimeError):
    """A provider reply arrived, but its usage cannot be settled."""

    def __init__(self, receipt):
        super().__init__("服务方返回的用量相互矛盾，已保留本次预留。请先核对回执。")
        self.receipt = receipt


class Incomplete(RuntimeError):
    """There is a provider response, but no admissible manuscript."""

    def __init__(self, tokens, message, *, stop_reason=None, usage=None, reasoning_only=False, visible_empty=True):
        super().__init__(message)
        self.tokens = tokens
        self.stop_reason = stop_reason
        self.usage = usage or {}
        self.reasoning_only = reasoning_only
        self.visible_empty = visible_empty


def _incomplete_response(result, observed):
    """Only settle failed turns when the provider returned reconcilable usage."""
    receipt = generation.classify(result)
    if not receipt.reconciled:
        return None
    return Incomplete(receipt.usage["reportedTotal"], "模型请求中断，已记录服务方回报的用量。请检查已保存的阶段稿。",
                      stop_reason=receipt.stop_reason, usage={**observed, **receipt.usage},
                      reasoning_only=receipt.reasoning_only, visible_empty=not receipt.text)


async def confirm(model, members, expected, overrides=None):
    setup = await inspect_setup()
    current = {s: setup.sisterModels.get(s) for s in members if s in setup.sisters}
    for name, ref in (overrides or {}).items():
        if name in current:
            current[name] = ref
    if (not setup.configured or not model or setup.coordinatorModel != model or current != expected
            or len(current) != len(members) or not all(current.values())):
        raise HTTPException(409, "模型或协作者已变化，请核对接收者后另建计划。")
    return getattr(setup, "modelCapabilities", None)


async def ask(model_ref, prompt, check, config=None):
    from misaka.ai.types import Context, SimpleStreamOptions, UserMessage
    from misaka.ai.utils.diagnostics import guardProviderAttempts
    from misaka.cli.auth_overview import create_auth_runtime
    from misaka.config import profiles
    from misaka.utils.js import AbortController

    rt = (await create_auth_runtime(read_only=False, refresh=False)).runtime
    resolved = profiles.resolve_model_reference(model_ref, rt, fallback_provider=model_ref.partition("/")[0])
    model = rt.getModel(*resolved.split("/", 1))
    if model is None or resolved != model_ref:
        raise HTTPException(409, "无法核对计划中指定的模型。")
    if config and capability(model)["fingerprint"] != config["fingerprint"]:
        raise Unsent("接收地址或模型能力已变化。未发出请求，请重新拟定计划。")
    try:
        effective, parameters = generation.single_turn(model, model_ref, config)
    except generation.InvalidSettings as error:
        raise Unsent(str(error)) from None
    observed = {}
    refusal = None
    control = AbortController()
    dispatched = False
    attempted = False

    def check_before_transport():
        nonlocal refusal
        try:
            check()
        except Unsent as exc:
            if not attempted:
                refusal = str(exc)
            raise

    def before_attempt():
        nonlocal attempted
        if attempted:
            raise RuntimeError("No additional transport attempt is authorized.")
        check_before_transport()
        attempted = True

    def before_send(payload, _model):
        nonlocal dispatched, refusal
        if dispatched:
            raise RuntimeError("Only one send is approved for this step.")
        check_before_transport()
        if effective:
            try:
                observed.update(generation.prepare(payload, _model, effective))
            except (generation.InvalidSettings, generation.TooLarge) as error:
                refusal = str(error)
                raise Unsent(refusal) from None
        dispatched = True
        return payload

    context = Context(messages=[UserMessage(content=prompt, timestamp=int(time.time() * 1000))])
    step5 = model_ref == "step5-air/step-5"
    options = SimpleStreamOptions(signal=control.signal, onPayload=before_send, **parameters)
    check()
    with guardProviderAttempts(before_attempt):
        stream = rt.streamSimple(model, context, options)
        try:
            async with asyncio.timeout(180):
                result = await _receive(stream)
        finally:
            control.abort()
            await stream.settled()
    if refusal and not attempted:
        raise Unsent(refusal)
    receipt = generation.classify(result)
    if receipt.usage_status == "conflicting":
        raise ConflictingReceipt(receipt)
    if result.stopReason not in ("stop", "length"):
        if dispatched or attempted:
            failure = _incomplete_response(result, observed)
            if failure is not None:
                raise failure
        if model.provider.startswith("desktop-chatgpt-"):
            if not (dispatched or attempted):
                raise Unsent("未向 ChatGPT 发送请求，请重新核对订阅授权。")
            raise HTTPException(409, "ChatGPT 请求未正常完成，请核对授权与套餐用量。未自动改用其他计费方式。")
        # Only the adapter with the mandatory pre-transport callbacks has
        # evidence of a local rejection. Other failures stay conservative.
        if step5 and not (dispatched or attempted):
            raise Unsent()
        raise RuntimeError("No complete reply")
    response_model = getattr(result, "responseModel", None)
    if step5 and response_model not in (None, "", "step-5"):
        raise Incomplete(result.usage.totalTokens or None, "网关回报的模型与此计划不符，未采用返回内容。")
    total = receipt.usage.get("reportedTotal") or None
    usage = {**observed, **receipt.usage}
    if not receipt.text:
        message = ("本次输出达到上限，记录了推理用量但没有可见正文。"
                   if receipt.reasoning_only and receipt.stop_reason == "length" else
                   "模型没有返回正文。请检查输出上限和模型配置。")
        raise Incomplete(total, message, stop_reason=receipt.stop_reason, usage=usage,
                         reasoning_only=receipt.reasoning_only)
    text = receipt.text
    if manuscript_sink.get():
        # The first and last whitespace may be a table separator or Python indentation.
        text = "".join(read_field(block, "text") for block in result.content
                       if read_field(block, "type") == "text")
    report = (text, total, receipt.kind == "truncated", response_model)
    return (*report, usage) if config else report
