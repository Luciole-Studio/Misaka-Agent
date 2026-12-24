"""Opt-in native workflow bridge for formal Desk plans.

Translates compatible formal Desk plans (engine='native') into the existing
native research store and workflow.run via research.Research.launch, without
altering or falling back to the scoped Desk runner.
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from types import SimpleNamespace

from starlette.exceptions import HTTPException

from misaka.core.platform import budget, cards, tasks
from misaka.core.research import desk_scope, modes, runs
from misaka.core.research.scope import MARKER, effective_call_cap
from misaka.serve import desk_store as store
from misaka.serve import recovery, research, research_store


def is_native(run: dict | None) -> bool:
    return bool(run and run.get("driver") == "native")


def _has_custom_generation(settings) -> bool:
    if settings is None:
        return False
    return bool(settings.maxOutput or settings.contextWindow or settings.reasoning != "auto")


def validate_request(data) -> None:
    """Reject incompatible Desk Plan fields before creating or dispatching a native run."""
    if data.practice:
        raise HTTPException(400, "演示模式不能使用原生研究引擎。")
    if data.independent or data.twoReaders or data.differentModels:
        raise HTTPException(400, "原生研究引擎不支持独立初读隔离，请改用默认引擎或关闭独立初读。")
    if len(data.question.strip()) < 2:
        raise HTTPException(400, "请补充研究问题。")
    if len(set(data.members)) != len(data.members) or "总管" in data.members:
        raise HTTPException(400, "请为每位成员指定不同身份。")
    if data.mode == "deep" and len(data.members) < 2:
        raise HTTPException(400, "深度研究至少需要两位成员。")
    extra_models = set(data.memberModels) - set(data.members)
    if extra_models:
        raise HTTPException(409, "成员模型设置包含未选中的成员，请核对计划。")
    if data.limit < 1:
        raise HTTPException(400, "原生研究需要大于 0 的调用上限。")
    try:
        cap = effective_call_cap(data.limit)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    if cap is None or cap < data.limit:
        raise HTTPException(409, "本次计划超过项目调用上限，请缩小调用额度。")
    if data.method is not None:
        raise HTTPException(409, "原生研究引擎不支持加载研究方法或工具绑定，请改用默认引擎。")
    if data.derivedFrom is not None:
        raise HTTPException(409, "原生研究引擎不支持关联旧共读稿件，请改用默认引擎。")
    if data.allowSupplement is False:
        raise HTTPException(409, "原生研究引擎无法关闭后续补查，请改用默认引擎或允许补充取证。")
    if _has_custom_generation(data.generationSettings) or any(
        _has_custom_generation(val) for val in data.rolesGeneration.values()
    ):
        raise HTTPException(409, "原生研究使用原生角色配置，不支持自定义生成参数。请改用默认引擎或恢复自动设置。")


def resolve_limits(data) -> dict:
    raw = {"mode": data.mode, "plan_approval": bool(data.planApproval)}
    if data.outputLanguage:
        raw["output_language"] = data.outputLanguage
    try:
        return modes.for_start(raw, {})
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


async def verify_models(wid: str, run: dict) -> dict:
    """Confirm requested Desk models match the live native role configuration."""
    expected = run.get("nativeModels")
    verified = await research.executable_models(wid, expected)
    if run["model"] != verified["model"]:
        raise HTTPException(409, "总管模型与原生角色配置不一致，请核对后重新发起。")
    sisters = verified["sisterModels"]
    member_models = run.get("memberModels", {})
    if not run["members"] or set(run["members"]) != set(sisters) or member_models != sisters:
        raise HTTPException(409, "原生研究需要完整确认全部协作者及其接收模型。只邀请部分成员时请使用共读分工。")
    return verified


def build_excerpt(root, wid: str, run: dict, *, planning=False) -> tuple[str, list[str]]:
    """Build a frozen sources.md containing ONLY approved pages and selected note excerpts."""
    _, pages = store.permitted(root, wid, run)
    grants = desk_scope.materials(run)
    sections = []
    has_text = False
    for key, text in pages.items():
        number, page_num = desk_scope.address(key)
        grant = grants[number - 1]
        if planning and grant["sourceId"] in run.get("_memberFirstSourceIds", []):
            sections.append(f"[{number}:{page_num}] 此页先由成员独立查阅。请安排成员调查，允许零发现。")
            continue
        printed = grant.get("printedPages", {}).get(str(page_num))
        header = f"[{number}:{page_num}]" + (f" (原书页码: {printed})" if printed else "")
        body = text.strip()
        if body:
            has_text = True
        sections.append(f"{header}\n{text}")
    if not has_text:
        raise HTTPException(409, "授权页缺少可读文字，未派发原生研究。")
    chosen = [] if planning else run.get("chosen") or []
    if chosen:
        note_lines = [
            "# Selected author notes",
            "Only the author-selected excerpts below are shared. Unselected notes and unselected fields are omitted.",
        ]
        for item in chosen:
            note_lines.append(f"- [{item['sourceNumber']}:{item['page']}] ({item['part']}) {item['value']}")
        sections.append("\n".join(note_lines))
    return "\n\n".join(sections), [g["sourceId"] for g in grants]


def _withdraw_folder(root: Path, folder_path: str, digest: str) -> None:
    try:
        folder = Path(folder_path)
        if (
            folder.parent == root / "studies"
            and folder.resolve() == folder
            and folder.is_dir()
            and (folder / MARKER).is_file()
            and (folder / "sources.md").stat().st_nlink == 1
            and research_store.excerpt_digest(folder) == digest
        ):
            (folder / "sources.md").write_text("已撤销此材料的访问授权。\n", encoding="utf-8")
            brief = folder / "planning.md"
            if brief.exists() and brief.resolve() == brief and brief.stat().st_nlink == 1:
                brief.write_text("已撤销此材料的访问授权。\n", encoding="utf-8")
    except (OSError, HTTPException):
        pass


def _update_desk(root, wid: str, rid: str, updater) -> dict:
    with store.transaction(root, wid) as (db, state):
        run = store.find(state["runs"], rid)
        updater(run)
        store.save(db, wid, state)
        return state


def _mark_interrupted_sync(root, wid: str, rid: str, attempt: str | None, error: str, native_run=None) -> dict:
    def apply(run):
        if attempt and run.get("_attempt") not in (None, attempt):
            return
        if native_run is not None:
            run["nativeRunId"] = native_run["id"]
        if run["status"] != "revoked":
            run.update(status="interrupted", phase="原生研究启动失败", error=error, _owner=None, _attempt=None)

    return _update_desk(root, wid, rid, apply)


async def approve_and_launch(app, root: Path, wid: str, run_snapshot: dict, request_id: str) -> dict:
    """Create the native study row using the Desk run ID and launch via Research.launch."""
    rid = run_snapshot["id"]
    attempt = run_snapshot.get("_attempt")
    manager = research._manager(app)
    native_run = None
    try:
        async with manager.lock:
            if runs.get(manager.con, rid) is not None:
                raise HTTPException(409, "原生研究编号已存在，请刷新核对。")
            excerpt, source_ids = await asyncio.to_thread(build_excerpt, root, wid, run_snapshot)
            folder = await asyncio.to_thread(
                research_store.study_folder, root, wid, source_ids, run_snapshot["question"], excerpt=excerpt
            )
            verified_models = run_snapshot["nativeModels"]
            if run_snapshot.get("_memberFirstSourceIds"):
                brief, _ = await asyncio.to_thread(build_excerpt, root, wid, run_snapshot, planning=True)
                (Path(folder) / "planning.md").write_text(brief, encoding="utf-8", newline="")
            cap = effective_call_cap(run_snapshot["limit"])
            await asyncio.to_thread(cards.init_project, folder, draft_brief=False, git=False)
            runs.init(manager.con)
            with tasks.write_txn(manager.con):
                native_run = runs.create(
                    manager.con,
                    workspace=folder,
                    question=run_snapshot["question"],
                    limits=run_snapshot["limits"],
                    token_start=budget.spent(manager.con),
                    reserved_id=rid,
                )
                research_store.bind(
                    manager.con,
                    root,
                    native_run,
                    SimpleNamespace(workspaceId=wid, sourceIds=source_ids, question=run_snapshot["question"]),
                    verified_models,
                    cap,
                    desk_digest=research_store.excerpt_digest(folder),
                )

            def link(record):
                if record["status"] != "running" or record.get("_attempt") != attempt:
                    raise HTTPException(409, "研究已停止或撤权。")
                record.update(nativeRunId=rid, phase="已派发原生研究")

            state = await asyncio.to_thread(_update_desk, root, wid, rid, link)
            await manager.launch({"workspace_id": wid}, native_run)
            return state
    except Exception as exc:
        if native_run is not None:
            try:
                runs.set_state(manager.con, rid, status="stopped", phase="launch_failed")
            except Exception:
                logging.getLogger(__name__).warning("Failed to mark native run %s as launch_failed", rid, exc_info=True)
        message = exc.detail if isinstance(exc, HTTPException) else "原生研究启动失败，未回退到旧引擎。"
        await asyncio.to_thread(_mark_interrupted_sync, root, wid, rid, attempt, message, native_run)
        raise


async def stop(app, root: Path, wid: str, rid: str) -> None:
    """Request stop on the registered native run without starting the scoped runner."""
    manager = research._manager(app)
    async with manager.lock:
        try:
            row, native_run = research_store.lookup(manager.con, root, rid)
        except HTTPException as exc:
            if exc.status_code == 404:
                return
            raise
        if row["workspace_id"] != wid or row["desk_digest"] is None:
            raise HTTPException(409, "研究归属不匹配。")
        if native_run["status"] in runs.ACTIVE:
            if rid in manager.jobs:
                manager.stops.add(rid)
            runs.request_stop(manager.con, rid)


async def resume(app, root: Path, wid: str, run_snapshot: dict, request_id: str) -> None:
    """Resume the registered native run via recovery.control_run and Research.launch."""
    rid = run_snapshot["id"]
    attempt = run_snapshot.get("_attempt")
    manager = research._manager(app)
    try:
        async with manager.lock:
            row, native_run = research_store.lookup(manager.con, root, rid)
            if row["workspace_id"] != wid:
                raise HTTPException(403, "研究归属不匹配。")
            research_store.check_desk_grant(row, native_run["workspace"], dispatch=True)
            calls = research_store.call_status(manager.con, rid, row["call_cap"])
            if calls["remaining"] <= 0:
                raise HTTPException(409, "调用已达到批准上限，不会自动增加。")
            if calls["inFlight"] or calls["unknown"]:
                raise HTTPException(409, "尚有在途或未确认的调用，请先核对回执。")
            await recovery.control_run(
                recovery.RunCommand(
                    manager.con,
                    native_run,
                    "resume",
                    request_id,
                    # Desk request IDs belong to desk_receipts, not the graph's receipt namespace.
                    lambda **kwargs: manager.launch(row, native_run, **kwargs),
                    rid in manager.jobs,
                    "",
                )
            )
    except Exception as exc:
        message = exc.detail if isinstance(exc, HTTPException) else "原生研究恢复失败，未回退到旧引擎。"
        await asyncio.to_thread(_mark_interrupted_sync, root, wid, rid, attempt, message)
        raise


async def revoke(app, root: Path, wid: str, rid: str) -> None:
    """Withdraw sources.md and stop/revoke the native run without touching the scoped runner."""
    manager = research._manager(app)
    async with manager.lock:
        try:
            row, native_run = research_store.lookup(manager.con, root, rid, withdrawing=True)
        except HTTPException as exc:
            if exc.status_code == 404:
                return
            raise
        if row["workspace_id"] != wid or row["desk_digest"] is None:
            raise HTTPException(409, "研究归属不匹配。")
        if native_run["status"] in runs.ACTIVE:
            if rid in manager.jobs:
                manager.stops.add(rid)
            runs.request_stop(manager.con, rid)
        else:
            runs.set_state(manager.con, rid, phase="withdrawn", status="revoked", final_artifact="")
        await asyncio.to_thread(_withdraw_folder, root, native_run["workspace"], row["desk_digest"])
