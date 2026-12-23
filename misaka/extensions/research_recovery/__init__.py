"""Conversational Research recovery assistant and failure-receipt explainer for Last Order.

Keeps user-facing proactive recovery prompts, confirmation-gated handoff into ResearchPart's native
``/research resume`` command, and plain-language failure receipt lookup cleanly isolated inside
``misaka/extensions/research_recovery``, while delegating ownership safety to ``misaka.core.research.recovery``.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from misaka.ai.utils.diagnostics import recentFailureReceipts
from misaka.ai.utils.typebox_helpers import typeboxSchema
from misaka.config import CFG, home
from misaka.core.extensions.types import ToolDefinition
from misaka.core.platform import tasks as task_store
from misaka.core.research import recovery, runs

EXTENSION_NAME = "research_recovery"
BUILTIN = True
ROLES = {"last_order"}
SESSION_KINDS = {"foreground", "dm"}
_LOG = logging.getLogger("misaka.extensions.research_recovery")

# Error prose, identifiers and role details stay in the local diagnostic ledger.
_MODEL_RECEIPT_FIELDS = (
    "category", "origin", "stage", "status_code", "callback", "attempts", "retry_delays_ms",
    "provider_attempts", "provider_retry_delays_ms", "session_attempts", "session_retry_delays_ms",
    "active_concurrency", "stop_reason", "timestamp",
)


def model_facing_receipt(receipt: dict[str, Any]) -> dict[str, Any]:
    return {key: receipt[key] for key in _MODEL_RECEIPT_FIELDS if key in receipt}


class ResumeAssistantParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    choice: int = Field(1, ge=1, description="1-based index from the detected interrupted research list.")
    run_id: str | None = Field(None, description="Optional explicit research run ID if named.")
    user_confirmed: bool = Field(
        False,
        description="Must be true ONLY after the user explicitly replied yes to resume in this conversation.",
    )
    dismiss: bool = Field(
        False,
        description="Set true if the user declined resuming right now so Last Order stops asking this session.",
    )
    adopt_here: bool = Field(
        False,
        description="Set true only if the user explicitly agrees to resume in this window when the run belonged to another session.",
    )
    clarification: str = Field("", description="Optional clarification text supplied by the user.")


class ExplainFailureParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str | None = Field(None, description="Optional provider filter (e.g. openai-codex, anthropic).")
    limit: int = Field(5, ge=1, le=20, description="Number of recent failure receipts to inspect.")


def _connect_board():
    con = task_store.connect(CFG["db"])
    runs.init(con)
    return con


def _workspace_of(ctx: Any) -> str:
    cwd = getattr(ctx, "cwd", None)
    if cwd:
        return os.path.realpath(cwd)
    sm = getattr(ctx, "sessionManager", None)
    get_cwd = getattr(sm, "getCwd", None)
    if callable(get_cwd):
        val = get_cwd()
        if val:
            return os.path.realpath(val)
    return os.path.realpath(os.getcwd())


def _session_id_of(ctx: Any) -> str | None:
    sm = getattr(ctx, "sessionManager", None)
    if sm is None:
        return None
    get_id = getattr(sm, "getSessionId", None)
    return get_id() if callable(get_id) else getattr(sm, "sessionId", None)


def _session_file_of(ctx: Any) -> str | None:
    sm = getattr(ctx, "sessionManager", None)
    if sm is None:
        return None
    get_file = getattr(sm, "getSessionFile", None)
    return get_file() if callable(get_file) else getattr(sm, "sessionFile", None)


def _recoverable_prompt_candidates(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Single source of truth for the numbered recoverable runs shown to Last Order and resolved by choice."""
    return [item for item in items if item.get("state") == "recoverable" and item.get("awaiting_approval_nodes")]


def _format_startup_banner(candidates: list[dict[str, Any]]) -> str | None:
    if not candidates:
        return None
    if len(candidates) == 1:
        item = candidates[0]
        count = len(item["awaiting_approval_nodes"])
        topic = (item.get("question") or "未命名研究").splitlines()[0][:48]
        return f"检测到中断的研究《{topic}》（{count} 个待批准方案已完整保存）。直接在对话框回复「恢复」即可继续审批。"
    lines = ["检测到多个中断且有待批准方案的研究（方案均已完整保存，直接回复「恢复第 N 个」即可继续）："]
    for idx, item in enumerate(candidates, start=1):
        topic = (item.get("question") or "未命名研究").splitlines()[0][:48]
        lines.append(f"  {idx}. 《{topic}》（{len(item['awaiting_approval_nodes'])} 个待批方案）")
    return "\n".join(lines)


def _format_recovery_section(items: list[dict[str, Any]]) -> str:
    recoverable = _recoverable_prompt_candidates(items)
    live_or_uncertain = [item for item in items if item["state"] in {"live", "unverified"} and item["awaiting_approval_nodes"]]
    lines = []
    if recoverable:
        lines.append("## Interrupted research runs ready to resume (ask the user)")
        lines.append(
            "The following interrupted research run(s) have saved plans waiting for approval. "
            "Proactively tell the user in plain, reassuring language that their saved plans are intact, "
            "and ask if they want you to resume now (they only need to reply yes / 恢复). "
            "NEVER call `misaka_research_resume_assistant` until the user explicitly confirms; "
            "NEVER auto-approve any research plan on the user's behalf."
        )
        for idx, item in enumerate(recoverable, start=1):
            q = (item["question"] or "(untitled)").splitlines()[0][:80]
            count = len(item["awaiting_approval_nodes"])
            lines.append(f"- #{idx}: {item['run_id']} | topic: {q} | saved plans awaiting approval: {count}")
    if live_or_uncertain:
        lines.append("## Research runs still active or unverified (do NOT take over)")
        lines.append(
            "Do NOT offer to force-take over these runs; tell the user they appear active or unverified in another window."
        )
        for item in live_or_uncertain:
            lines.append(f"- {item['run_id']} ({item['state']}): {item.get('message') or 'check original window'}")
    return "\n".join(lines)


def _session_location(ctx):
    path = _session_file_of(ctx)
    return _session_id_of(ctx), home.folded(path) if path else None


@dataclass(frozen=True)
class _ResumeRequest:
    run_id: str
    origin: tuple
    adopt_here: bool
    clarification: str
    selection: recovery.ResumeSelection

    def in_origin(self, ctx):
        try:
            return self.origin == _session_location(ctx)
        except RuntimeError:
            return False  # The originating extension context was retired.

    def submit(self, ctx):
        submit = getattr(ctx, "submitCoreCommand", None)
        if not callable(submit):
            raise TypeError("This session host does not support confirmed Research command handoff.")
        result = submit("research", {
            "run_id": self.run_id, "user_confirmed": True,
            "adopt_here": self.adopt_here, "clarification": self.clarification,
            "selection": self.selection,
        })
        if not inspect.isawaitable(result):
            raise RuntimeError("The Research driver did not return a resume receipt.")
        return asyncio.ensure_future(result)


async def _refresh_state(state: dict[str, Any], ctx: Any) -> list[dict[str, Any]]:
    with closing(_connect_board()) as con:
        found = await recovery.inspect_recoverable_runs(
            con,
            workspace=_workspace_of(ctx),
            session_id=_session_id_of(ctx),
        )
    visible = [item for item in found if item["run_id"] not in state["dismissed"]]
    state["runs"] = visible
    # A choice refers to what was displayed, even when another run moves ahead of it.
    if not state.get("presented"):
        state["indexed_ids"] = [item["run_id"] for item in _recoverable_prompt_candidates(visible)]
    return visible


def _resolve_target(state: dict[str, Any], params: ResumeAssistantParams) -> dict[str, Any] | None:
    by_id = {item["run_id"]: item for item in state["runs"]}
    if params.run_id:
        return by_id.get(params.run_id.strip())
    indexed = state["indexed_ids"]
    if 1 <= params.choice <= len(indexed):
        return by_id.get(indexed[params.choice - 1])
    return None


def _prompt_current(items):
    # A slash command may have closed a run before this conversation's first model turn.
    # Recheck just the displayed choices once. A changed list requires a new decision.
    try:
        with closing(recovery._open_ro(Path(CFG["db"]).expanduser().resolve())) as con:
            return all(recovery.ResumeSelection.from_item(item).matches(con)
                       for item in items if item.get("awaiting_approval_nodes") and "waiting_plans" in item)
    except (OSError, sqlite3.Error, RuntimeError, ValueError):
        return False


async def _handoff_blocker(request: _ResumeRequest, ctx):
    if not request.in_origin(ctx):
        return "The original Last Order conversation has changed. Confirm again in the intended window.", {}
    with closing(_connect_board()) as con:
        run = runs.get(con, request.run_id)
        if not run or run["status"] == "done":
            return f"Research run {request.run_id} is no longer available to resume.", {}
        if not os.path.isdir(run["workspace"]):
            return f"The project folder for research run {request.run_id} is unavailable.", {}
        saved = run["root_session"]
        if saved != request.selection.saved_root:
            return "The saved window changed. Select the intended study again.", {}
        if saved and not request.adopt_here and home.folded(saved) != request.origin[1]:
            return (
                (f"Research run {request.run_id} belongs to another Last Order conversation. "
                 "Ask the user whether they want to switch back to that tab or resume here (adopt_here=true)."),
                {"needs_adopt_confirmation": True},
            )
        check = await recovery.verify_takeover(con, request.run_id)
        if not check.ok:
            return (
                check.message or f"Refused: research run {request.run_id} is still live or unverified.",
                {"state": check.state},
            )
        if not request.in_origin(ctx) or not request.selection.matches(con):
            return "The study or plan changed. Check /research status and select the intended study again.", {}
    return None


def _resume_response(text, run_id, *, resumed=False, **details):
    return {
        "content": [{"type": "text", "text": text}],
        "details": {"run_id": run_id, "resumed": resumed, **details},
    }


def _acknowledged(result, rid):
    return (
        isinstance(result, dict) and result.get("resumed") is True and result.get("run_id") == rid
        and type(result.get("awaiting_approval_count")) is int and result["awaiting_approval_count"] >= 0
    )


def _notify(ctx, text, level="info"):
    notify = getattr(getattr(ctx, "ui", None), "notify", None)
    if callable(notify):
        notify(text, level)


async def _notify_plain_hints(ctx, run_ids):
    for run_id in run_ids:
        with closing(_connect_board()) as con:
            hint = await recovery.for_run(con, run_id)
        if hint:
            _notify(ctx, hint, "info")


def register(harn: Any) -> None:
    state: dict[str, Any] = {
        "runs": [],
        "indexed_ids": [],
        "dismissed": set(),
    }
    pending: dict[str, _ResumeRequest] = {}
    inflight: set[str] = set()

    def dismiss(rid):
        state["dismissed"].add(rid)
        # Keep a gap instead of transferring the displayed choice to another study.
        # An explicit run_id resolves straight from `runs`, so a dismissed run must leave it too.
        state["runs"] = [item for item in state["runs"] if item["run_id"] != rid]
        pending.pop(rid, None)
        state.pop("prompt", None)

    async def session_start(event, ctx):
        origin = _session_location(ctx)
        if state.get("origin") != origin:
            state.update(origin=origin, runs=[], indexed_ids=[], dismissed=set(), presented=False, prompt="",
                         needs_new_turn=False)
            pending.clear()
        if state.get("presented"):
            return
        # Research hands over the runs it would have hinted about itself, so a failed refresh
        # here cannot leave the user without any prompt.
        handed_over = list(getattr(getattr(ctx, "sessionManager", None), "researchRecoveryPending", ()) or ())
        try:
            visible = await _refresh_state(state, ctx)
        except Exception as error:  # noqa: BLE001 - startup check must never block opening Last Order
            _LOG.warning("Research recovery check failed at session start: %s", error)
            try:
                await _notify_plain_hints(ctx, handed_over)
            except (OSError, ValueError, RuntimeError, sqlite3.Error):
                _notify(ctx, "暂时无法检查研究状态，稍后可用 /research status 检查。", "warning")
            return
        state["presented"] = True
        state["prompt"] = _format_recovery_section(visible)
        banner = _format_startup_banner(_recoverable_prompt_candidates(visible))
        uncertain = [item for item in visible if item["state"] == "unverified" and item["awaiting_approval_nodes"]]
        if uncertain:
            text = "有待批准的研究方案仍在保存记录中，暂时无法确认原窗口是否还在运行。可以先查看原窗口状态。"
            banner = f"{banner}\n{text}" if banner else text
        actions = [recovery.manual_action(item["run_id"], item.get("status")) for item in visible
                   if item["run_id"] in handed_over and not item["awaiting_approval_nodes"]]
        banner = "\n".join(filter(None, [banner, *actions]))
        if banner:
            _notify(ctx, banner)
        covered = {item["run_id"] for item in visible}
        await _notify_plain_hints(ctx, [run_id for run_id in handed_over if run_id not in covered])

    async def before_agent_start(event, ctx):
        sections = event["systemPromptOptions"]["sections"]
        # One introduction per opening. Ownership and the exact plan are checked on action.
        prompt_text = state.pop("prompt", "")
        if prompt_text and await asyncio.to_thread(_prompt_current, state["runs"]):
            sections["research_recovery"] = prompt_text
        else:
            sections.pop("research_recovery", None)

    async def resume_execute(tool_call_id, raw, signal, on_update, ctx):
        params = raw if isinstance(raw, ResumeAssistantParams) else ResumeAssistantParams(**(raw or {}))
        # If startup failed, a later query can display a menu, never confirm a number
        # the user has not seen. Repeated model calls during that turn cannot stand in
        # for a new decision.
        unseen = state.get("origin") != _session_location(ctx) or not state.get("presented")
        if unseen:
            await session_start({}, ctx)
        if (unseen and not params.run_id) or state.get("needs_new_turn"):
            is_idle = getattr(ctx, "isIdle", None)
            state["needs_new_turn"] = callable(is_idle) and not is_idle()
            menu = _format_startup_banner(_recoverable_prompt_candidates(state["runs"]))
            return _resume_response(
                (menu or "尚未获得可恢复的研究列表，可用 /research status 查看。")
                + "\n请用户核对后重新确认，本轮不执行恢复。", params.run_id, needs_confirmation=True,
            )
        target = _resolve_target(state, params)
        if target is None:
            return _resume_response("No matching interrupted research run was found to resume.", params.run_id)

        rid = target["run_id"]
        if params.dismiss:
            dismiss(rid)
            return {"content": [{"type": "text", "text": f"Noted: will not prompt again for {rid} during this session."}], "details": {}}

        if not params.user_confirmed:
            return _resume_response(
                "Refused: ask the user first and call this tool with user_confirmed=true only after they explicitly agree.",
                rid,
            )

        request = _ResumeRequest(rid, _session_location(ctx), params.adopt_here, params.clarification.strip(),
                                 recovery.ResumeSelection.from_item(target, _session_file_of(ctx)))
        try:
            blocker = await _handoff_blocker(request, ctx)
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
            return _resume_response(f"Could not verify research run {rid}: {error}", rid)
        if blocker:
            text, details = blocker
            return _resume_response(text, rid, **details)
        if not callable(getattr(ctx, "submitCoreCommand", None)):
            return _resume_response("This session host does not support confirmed Research command handoff.", rid)
        if rid in pending or rid in inflight:
            return _resume_response(f"Research run {rid} is already queued for recovery.", rid, handoff_scheduled=True)
        is_idle = getattr(ctx, "isIdle", None)
        if callable(is_idle) and not is_idle():
            pending[rid] = request
            return _resume_response(f"已排队恢复研究 {rid}，将在本轮结束后核查并接管。", rid, handoff_scheduled=True)

        inflight.add(rid)
        try:
            result = await request.submit(ctx)
        except (OSError, ValueError, TypeError, RuntimeError, sqlite3.Error) as error:
            return _resume_response(str(error), rid)
        finally:
            inflight.discard(rid)
        if not request.in_origin(ctx) or not _acknowledged(result, rid):
            return _resume_response(f"The Research driver did not confirm recovery of {rid}.", rid)
        dismiss(rid)
        count = result["awaiting_approval_count"]
        return _resume_response(
            f"Resumed research run {rid}. {count} saved plan(s) remain waiting for explicit user approval "
            "(none were auto-approved).", rid, resumed=True, awaiting_approval_count=count,
        )

    def settled_receipt(request, ctx, receipt):
        rid = request.run_id
        inflight.discard(rid)
        try:
            result = receipt.result() if not receipt.cancelled() else None
            text = f"研究 {rid} 尚未恢复，可再次确认后重试。"
        except Exception as error:  # noqa: BLE001 - surface a failed receipt without muting a retry
            result = None
            text = f"研究 {rid} 尚未恢复。{error}"
        if not request.in_origin(ctx):
            return
        if _acknowledged(result, rid):
            dismiss(rid)
            _notify(ctx, f"已恢复研究 {rid}，还有 {result['awaiting_approval_count']} 个方案等待批准。")
        else:
            _notify(ctx, text, "warning")

    async def agent_settled(event, ctx):
        state["needs_new_turn"] = False
        requests = list(pending.values())
        pending.clear()
        for request in requests:
            rid = request.run_id
            if event.get("aborted") or event.get("interrupted"):
                _notify(ctx, f"本轮已取消，研究 {rid} 保持原状。确认后可重试。")
                continue
            inflight.add(rid)
            try:
                blocker = await _handoff_blocker(request, ctx)
                if blocker:
                    raise RuntimeError(blocker[0])
                receipt = request.submit(ctx)
            except asyncio.CancelledError:
                inflight.discard(rid)
                raise
            except (OSError, ValueError, TypeError, RuntimeError, sqlite3.Error) as error:
                inflight.discard(rid)
                _notify(ctx, f"研究 {rid} 尚未恢复。{error}", "warning")
                continue
            # The request itself runs after all agent_settled handlers have returned.
            receipt.add_done_callback(lambda done, saved=request: settled_receipt(saved, ctx, done))

    async def explain_failure_execute(tool_call_id, raw, signal, on_update, ctx):
        params = raw if isinstance(raw, ExplainFailureParams) else ExplainFailureParams(**(raw or {}))
        from misaka.core.runtime_trace import current_scope

        session_id = _session_id_of(ctx)
        scope = current_scope(session_id)
        receipts = await asyncio.to_thread(
            recentFailureReceipts, limit=params.limit, provider=params.provider, session_id=session_id,
            run_id=scope.run_id if scope else session_id, main_only=True,
        ) if session_id else []
        if not receipts:
            return {"content": [{"type": "text", "text": "No recent model request failures have been recorded."}], "details": {}}
        return {"content": [{"type": "text", "text": json.dumps([model_facing_receipt(receipt) for receipt in receipts], ensure_ascii=False, indent=2)}], "details": {"count": len(receipts)}}

    harn.registerTool(ToolDefinition(
        name="misaka_research_resume_assistant",
        label="Resume interrupted research run",
        description=(
            "Safely resume an interrupted Research run after the user explicitly replies yes, by handing off to "
            "this window's Research driver. Never kills live processes and never auto-approves saved plans."
        ),
        parameters=typeboxSchema(ResumeAssistantParams),
        execute=resume_execute,
        promptSnippet="Safely resume an interrupted research run after user confirmation",
        promptGuidelines=[
            "Only call misaka_research_resume_assistant with user_confirmed=true after the user explicitly agrees to resume.",
            "If the user declines, call with dismiss=true so you do not keep asking in this session.",
            "Never approve any research node plan automatically when resuming.",
        ],
    ))

    harn.registerTool(ToolDefinition(
        name="misaka_explain_last_failure",
        label="Inspect recent provider failure receipts",
        description=(
            "Inspect failure receipts for recent main requests in this conversation only "
            "(attribution, stage, status code, retry counts and concurrency)."
        ),
        parameters=typeboxSchema(ExplainFailureParams),
        execute=explain_failure_execute,
        promptSnippet="Explain recent model/network errors in plain language using recorded diagnostic receipts",
        promptGuidelines=[
            "When the user asks why an error happened, call misaka_explain_last_failure and explain the root cause in plain language.",
        ],
    ))

    harn.on("session_start", session_start)
    harn.on("before_agent_start", before_agent_start)
    harn.on("agent_settled", agent_settled)


def activate(spec: Any):
    from misaka.core.research.wiring.node import node_identity

    if getattr(spec, "workflow_context", False) or getattr(spec, "node", None) or node_identity():
        return None
    return register
