"""Conversational Research recovery assistant and failure-receipt explainer for Last Order.

Keeps user-facing proactive recovery prompts, confirmation-gated handoff into ResearchPart's native
``/research resume`` command, and plain-language failure receipt lookup cleanly isolated inside
``misaka/extensions/research_recovery``, while delegating ownership safety to ``misaka.core.research.recovery``.
"""

from __future__ import annotations

import inspect
import json
import os
from contextlib import closing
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


def _build_resume_command(run_id: str, *, adopt_here: bool = False, clarification: str = "") -> str:
    parts = ["/research", "resume", run_id]
    if adopt_here:
        parts.append("--here")
    extra = clarification.strip()
    if extra:
        parts.append(extra)
    return " ".join(parts)


async def _refresh_state(state: dict[str, Any], ctx: Any) -> list[dict[str, Any]]:
    with closing(_connect_board()) as con:
        found = await recovery.inspect_recoverable_runs(
            con,
            workspace=_workspace_of(ctx),
            session_id=_session_id_of(ctx),
        )
    visible = [item for item in found if item["run_id"] not in state["dismissed"]]
    state["runs"] = visible
    state["indexed_ids"] = [item["run_id"] for item in _recoverable_prompt_candidates(visible)]
    return visible


def _resolve_target(state: dict[str, Any], params: ResumeAssistantParams) -> dict[str, Any] | None:
    by_id = {item["run_id"]: item for item in state["runs"]}
    if params.run_id:
        return by_id.get(params.run_id.strip())
    indexed = state.get("indexed_ids") or [item["run_id"] for item in _recoverable_prompt_candidates(state["runs"])]
    if 1 <= params.choice <= len(indexed):
        return by_id.get(indexed[params.choice - 1])
    return None


async def _handoff_resume(harn: Any, cmd: str) -> None:
    send = getattr(harn, "sendUserMessage", None)
    if not callable(send):
        raise RuntimeError("This session host does not support extension command handoff (sendUserMessage).")
    result = send(cmd, {"deliverAs": "followUp", "expandPromptTemplates": True})
    if inspect.isawaitable(result):
        await result


def register(harn: Any) -> None:
    state: dict[str, Any] = {
        "runs": [],
        "indexed_ids": [],
        "dismissed": set(),
    }

    async def session_start(event, ctx):
        try:
            visible = await _refresh_state(state, ctx)
        except Exception:  # noqa: BLE001 - startup check must never block opening Last Order
            return
        banner = _format_startup_banner(_recoverable_prompt_candidates(visible))
        notify = getattr(getattr(ctx, "ui", None), "notify", None)
        if banner and callable(notify):
            notify(banner, "info")

    async def before_agent_start(event, ctx):
        sections = event["systemPromptOptions"]["sections"]
        try:
            visible = await _refresh_state(state, ctx)
        except Exception:  # noqa: BLE001 - read-only check must never block ordinary chat
            sections.pop("research_recovery", None)
            return
        prompt_text = _format_recovery_section(visible)
        if prompt_text:
            sections["research_recovery"] = prompt_text
        else:
            sections.pop("research_recovery", None)

    async def resume_execute(tool_call_id, raw, signal, on_update, ctx):
        params = raw if isinstance(raw, ResumeAssistantParams) else ResumeAssistantParams(**(raw or {}))
        if not state["runs"]:
            await _refresh_state(state, ctx)
        target = _resolve_target(state, params)
        if target is None:
            return {"content": [{"type": "text", "text": "No matching interrupted research run was found to resume."}], "details": {}}

        rid = target["run_id"]
        if params.dismiss:
            state["dismissed"].add(rid)
            state["indexed_ids"] = [x for x in state["indexed_ids"] if x != rid]
            return {"content": [{"type": "text", "text": f"Noted: will not prompt again for {rid} during this session."}], "details": {}}

        if not params.user_confirmed:
            return {
                "content": [{
                    "type": "text",
                    "text": "Refused: ask the user first and call this tool with user_confirmed=true only after they explicitly agree.",
                }],
                "details": {},
            }

        with closing(_connect_board()) as con:
            check = await recovery.verify_takeover(con, rid)
            if not check.ok:
                return {
                    "content": [{
                        "type": "text",
                        "text": check.message or f"Refused: research run {rid} is still live or unverified; existing state untouched.",
                    }],
                    "details": {"state": check.state},
                }
            run = runs.get(con, rid)
            saved_root = run["root_session"] if run else None
            here = _session_file_of(ctx)
            if saved_root and here and not params.adopt_here and home.folded(saved_root) != home.folded(here):
                return {
                    "content": [{
                        "type": "text",
                        "text": (
                            f"Research run {rid} belongs to another Last Order conversation. "
                            "Ask the user whether they want to switch back to that tab or resume here (adopt_here=true)."
                        ),
                    }],
                    "details": {"needs_adopt_confirmation": True, "run_id": rid},
                }

        cmd = _build_resume_command(rid, adopt_here=params.adopt_here, clarification=params.clarification)
        await _handoff_resume(harn, cmd)
        state["dismissed"].add(rid)
        state["indexed_ids"] = [x for x in state["indexed_ids"] if x != rid]
        count = len(target.get("awaiting_approval_nodes") or [])
        return {
            "content": [{
                "type": "text",
                "text": (
                    f"Handed off `{cmd}` to this window's Research driver. "
                    f"{count} saved plan(s) remain waiting for explicit user approval (none were auto-approved)."
                ),
            }],
            "details": {"run_id": rid, "resumed": True, "command": cmd, "awaiting_approval_count": count},
        }

    async def explain_failure_execute(tool_call_id, raw, signal, on_update, ctx):
        params = raw if isinstance(raw, ExplainFailureParams) else ExplainFailureParams(**(raw or {}))
        receipts = recentFailureReceipts(limit=params.limit, provider=params.provider)
        if not receipts:
            return {"content": [{"type": "text", "text": "No recent model request failures have been recorded."}], "details": {}}
        return {"content": [{"type": "text", "text": json.dumps(receipts, ensure_ascii=False, indent=2)}], "details": {"count": len(receipts)}}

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
            "Inspect sanitized diagnostic receipts for recent model/provider failures (5-category attribution, stage, "
            "status code, request/response IDs, retry counts, concurrency) so Last Order can explain errors in plain language."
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


def activate(_spec: Any):
    return register
