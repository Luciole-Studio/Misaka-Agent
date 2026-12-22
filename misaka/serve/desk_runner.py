"""A single writer per approved attempt. Persist a reservation before a provider call."""
from __future__ import annotations

import asyncio
from functools import partial

from starlette.exceptions import HTTPException

from misaka.core.research import desk as engine
from misaka.core.research import desk_scope, desk_tools, drafts
from misaka.serve import desk_board, desk_model, generation, market, preferences
from misaka.serve import desk_store as store


def budget(limit):
    from misaka.core.research.scope import effective_call_cap

    try:
        return effective_call_cap(limit)
    except ValueError:
        raise HTTPException(409, "请先核对项目调用上限。") from None


async def validate_plan(run):
    if not run["practice"]:
        if any(row.get("status") == "unknown" and row.get("usageStatus") == "conflicting"
               for row in run.get("receipts", ())):
            raise HTTPException(409, "已有用量矛盾的请求，请先核对回执。")
        if budget(run["limit"]) < run["limit"]:
            raise HTTPException(409, "本次计划超过项目上限，请缩小调用额度。")
        prefs = preferences.effective(run.get("workspaceId"))
        stage_models = {name: prefs.stageModels[stage] for name in run["members"]
                        if (stage := generation.stage_for(run, name)) in prefs.stageModels}
        with preferences.research_scope(run.get("workspaceId")):
            capabilities = await desk_model.confirm(run["model"], run["members"], run["memberModels"], stage_models)
        if capabilities is not None and "generationSettings" in run:
            resolved = generation.plan_options(run, prefs, capabilities)
            stages = generation.phase_options(run, prefs, capabilities, resolved)
            if "generationResolved" in run and (resolved != run["generationResolved"]
                                                or run.get("generationByStage", {}) != stages):
                raise HTTPException(409, "模型、接收地址或生成参数已变化。请修改计划后重新批准。")
            if stages:
                run["generationByStage"] = stages
            return resolved
        if (run.get("generationResolved") or run.get("generationSettings") or run.get("rolesGeneration")
                or prefs.allowedLocalModel):
            raise HTTPException(409, "暂时无法核对模型参数，请检查服务。")


def current(state, rid, attempt):
    run = store.find(state["runs"], rid)
    if run["status"] != "running" or run["_attempt"] != attempt:
        raise asyncio.CancelledError
    store.validate_origins(state, run)
    return run


def check(root, wid, rid, attempt):
    with store.transaction(root, wid) as (db, state):
        run = current(state, rid, attempt)
        if run.get("_goalId"):
            from misaka.serve.goal_service import check_grant
            check_grant(db, run)
        if run.get("_goalCloseout"):
            from misaka.core import goal, goal_research
            try:
                goal_research.check_closeout_parent(run, store.find(state["runs"], run["_goalParent"]))
            except goal.GoalConflict as exc:
                raise desk_model.Unsent(str(exc)) from None
        preferences.enforce_research(wid, run)
        market.validate(root, wid, run)
        if run.get("nativeRunId"):
            desk_board.verify(db, run)
        if not run["practice"] and run["used"] > budget(run["limit"]):
            raise HTTPException(409, "项目调用上限已变化。")
        store.permitted(root, wid, run)


def _handoff(root, wid, run, stage, pages):
    market.validate(root, wid, run)
    config = generation.config_for(run, stage)
    grant = config["contextWindow"] - config["maxOutput"] if config else None
    # Start with the full useful budget. Recompute after methods and handoff
    # overhead, preserving authorized originals at both ends and the middle.
    chars = min(500_000, grant * 3) if grant else None
    while True:
        coverage = []
        request = {**run, "_pageBudget": chars, "_pageCoverage": coverage} if config else run
        prompt, used = desk_tools.handoff(request, stage, pages, run["_sealed"])
        directory = stage["kind"] == "select" or desk_tools.can_lookup(run, stage, pages, used, run["_sealed"])
        prompt, applied = market.apply_method(root, wid, run, stage, prompt)
        if not config:
            return prompt, used, directory, applied, coverage
        estimate = generation.payload_tokens({"messages": [{"role": "user", "content": prompt}]})
        if estimate + 32 <= grant:
            return prompt, used, directory, applied, coverage
        if not coverage or chars <= max(64, len(coverage) * 32):
            raise HTTPException(409, "材料目录、必需原文与研究要求超出窗口，尚未发送。请减少页段或调整窗口。")
        chars = max(len(coverage) * 32, int(chars * min(.75, grant / estimate)))


def start_step(root, wid, rid, attempt):
    with store.transaction(root, wid, board=True) as (db, state):
        run = current(state, rid, attempt)
        if run.get("_goalId"):
            from misaka.serve.goal_service import check_grant
            check_grant(db, run)
        preferences.enforce_research(wid, run)
        source, pages = store.permitted(root, wid, run)
        from misaka.serve.desk_extensions import park
        if park(db,wid,state,run):
            return None
        stage = run["stages"][len(run["_sealed"])]
        request = run
        if run.get("_goalCloseout"):
            from misaka.core import goal_research
            parent = store.find(state["runs"], run["_goalParent"])
            request = {**run, "question": goal_research.closeout_question(run, parent)}
        prompt, used, directory, applied, coverage = _handoff(root, wid, request, stage, pages)
        if not used and stage["kind"] != "select":
            raise HTTPException(409, "授权页缺少可读文字，已暂停。")
        if not run["practice"]:
            left = budget(run["limit"]) - run["used"]
            if left < len(run["stages"]) - len(run["_sealed"]):
                raise HTTPException(409, "剩余额度不足以完成已批准步骤。不会自动追加请求。")
            run["used"] += 1
        model = run["memberModels"].get(stage["by"], run["model"])
        locations = [desk_scope.location(run, k) for k in used]
        first = set(desk_scope.first_pages(pages)) if stage["kind"] != "cold" else set()
        receipt = {"id": store.token(), "by": stage["by"], "kind": stage["kind"],
                   "firstPages": [desk_scope.address(k)[1] for k in used if k in first],
                   "model": model, "locations": locations, "pages": [p["page"] for p in locations],
                   "sourceVersion": source.digest, "status": "reserved"}
        if coverage:
            receipt["pageCoverage"] = coverage
        if applied:
            receipt["method"] = applied
        receipt.update(requestId=receipt["id"], role=stage["kind"], inputChars=len(prompt),
                       stageIndex=len(run["_sealed"]))
        if directory:
            receipt["directoryPages"] = [desk_scope.address(k)[1] for k in pages]
            receipt["directoryLocations"] = [desk_scope.location(run, k) for k in pages]
        if run.get("nativeRunId"):
            desk_board.reserve(db, root, wid, run, receipt, stage)
        if stage["kind"] not in ("select", "cold"):
            for item in run.get("inquiries", []):
                if item["by"] == stage["by"] and item["status"] == "queued":
                    item.update(status="sent", requestId=receipt["id"])
        run["receipts"].append(receipt)
        run["phase"] = stage["label"]
        store.save(db, wid, state)
        return stage, {n: pages[n] for n in used}, prompt, model


def _save_fragment(root, wid, rid, attempt, receipt_index, text):
    """Persist a visible work in progress without advancing the author's edit revision."""
    with store.transaction(root, wid) as (db, state):
        run = store.find(state["runs"], rid)
        if (run.get("_attempt") != attempt or run["status"] != "running"
                or len(run["receipts"]) != receipt_index + 1):
            return
        receipt = run["receipts"][receipt_index]
        if receipt["status"] != "reserved" or receipt["kind"] not in ("draft", "final"):
            return
        if not store.preview_permitted(root, wid, state, run):
            return
        text = engine.split_decisions(run, text)[0]
        if not text or text.lstrip().startswith("MISAKA_TOOL"):
            return
        # A cancelled await can finish after a newer, longer snapshot.
        if len(text) <= len(receipt.get("partialText", "")):
            return
        index = state["runs"].index(run)
        path = f"$.runs[{index}].receipts[{receipt_index}].partialText"
        db.execute("UPDATE desks SET document=json_set(document,?,?) WHERE workspace=?", (path, text, wid))


def _continue_or_revise(state, run, answer):
    from misaka.core import goal, goal_research

    parent = store.find(state["runs"], run["_goalParent"])
    if run.get("_goalCloseout"):
        try:
            goal_research.check_closeout_parent(run, parent)
        except goal.GoalConflict as exc:
            raise ValueError(str(exc)) from None
        return drafts.continue_text(goal_research.cut_final(parent), answer)
    if run["receipts"][-1].get("truncated"):
        raise ValueError("修订内容中断，已保留原稿。")
    return goal_research.merge_revision(parent, answer)


def _recover_draft(db, root, wid, run):
    """Use the same sealed-reader and source checks as explicit close. Never retry a charge."""
    from misaka.serve import desk_actions
    if (run.get("toolRequest") or run.get("extension") or not desk_tools.releasable(run)
            or run["receipts"][-1]["kind"] not in ("review", "final")):
        return False
    desk_board.stop(db, run)
    run.update(status="interrupted", _owner=None, _attempt=None)
    desk_actions.control(root, wid, run, "close")
    run.update(delivery="partial", phase="已保存阶段稿，复核或交稿未完成")
    if run.get("nativeRunId"):
        desk_board.partial(db, run)
    return True


def finish_step(root, wid, rid, attempt, stage, answer):
    with store.transaction(root, wid, board=True) as (db, state):
        run = current(state, rid, attempt)
        source, pages = store.permitted(root, wid, run)
        run["receipts"][-1]["status"] = "completed"
        if isinstance(answer, tuple):
            answer, tokens, truncated, *route = answer
            if route and route[0]:
                run["receipts"][-1]["responseModel"] = route[0]
            if len(route) > 1:
                run["receipts"][-1]["contextUsage"] = route[1]
            run["receipts"][-1]["tokens"] = tokens
            if truncated:
                run["receipts"][-1]["truncated"] = True
                run["partial"] = True
        receipt = run["receipts"][-1]
        receipt["stopReason"] = "length" if receipt.get("truncated") else "stop"
        if run.get("nativeRunId"):
            desk_board.settle(db, run, receipt)
        if stage["kind"] == "final" and run.get("_goalRevision") and run.get("_goalParent"):
            try:
                answer = _continue_or_revise(state, run, answer)
            except ValueError as exc:
                receipt["invalid"] = True
                receipt["partialText"] = engine.split_decisions(run, answer)[0]
                run.update(status="interrupted", phase="保留原稿，未应用本次修改", error=str(exc))
                desk_board.stop(db, run)
                run.update(_owner=None, _attempt=None)
                store.save(db, wid, state)
                return True
        if receipt.get("truncated") and stage["kind"] == "final":
            receipt["partialText"] = engine.split_decisions(run, answer)[0]
        else:
            receipt.pop("partialText", None)
        if run.get("toolBindings") and not receipt.get("truncated"):
            from misaka.serve import desk_bindings
            if desk_bindings.pause_for_tool(db, run, stage, answer):
                store.save(db, wid, state)
                return True
        if stage["kind"] == "select" or (stage["kind"] == "evidence" and answer.strip().startswith(desk_tools.LOOKUP)):
            initial = stage["kind"] == "select"
            if not initial:
                store.requeue_inquiries(run)
            selected = desk_tools.parse_selection(answer.strip().removeprefix(desk_tools.LOOKUP).strip(), pages)
            if not initial and not run.get("allowSupplement", True) and "directoryPages" in receipt:
                receipt["supplementDeclined"] = True
                run["_sealed"].append({"kind": "evidence", "by": stage["by"],
                                       "text": "作者已拒绝可选补证。此步骤没有新增事实，相关判断待核。"})
                store.save(db, wid, state)
                return False
            if not selected or (not initial and (stage.get("extra") or stage.get("readPages") or "directoryPages" not in receipt)):
                receipt["invalid"] = True
                run.update(status="interrupted", phase="选页未通过", error="选页无效或超出批准范围，未追加取材。")
                desk_board.stop(db, run)
                run.update(_owner=None, _attempt=None)
                store.save(db, wid, state)
                return True
            if not initial:
                run["stages"].insert(len(run["_sealed"]) + 1, {**stage, "readPages": selected, "label": "定向补证"})
            run["_sealed"].append({"kind": "select", "by": stage["by"], "pages": selected})
            receipt["selectedPages"] = [desk_scope.address(k)[1] for k in selected]
            receipt["selectedLocations"] = [desk_scope.location(run, k) for k in selected]
            store.save(db, wid, state)
            return False
        finished = stage["kind"] == "final"
        if finished:
            if receipt.get("truncated") and _recover_draft(db, root, wid, run):
                store.save(db, wid, state)
                return True
            run["memberQuestions"] = desk_tools.unresolved(run)
            body, decisions = engine.split_decisions(run, answer)
            result = engine.deliver(run, pages, source.name, body, decisions=decisions)
            if not result["versions"]:
                receipt["invalid"] = True
                # Keep a retryable final open when only member notes exist. An author can
                # still close explicitly, but notes alone must not replace a missing draft.
                saved_draft = any(item["kind"] == "draft" for item in run["_sealed"])
                if (saved_draft or run["used"] >= run["limit"]) and _recover_draft(db, root, wid, run):
                    store.save(db, wid, state)
                    return True
                store.requeue_inquiries(run)
                run.update(status="interrupted", phase="未收到可编辑的稿件", error="请核对额度，重试交稿或另存已完成的工作。")
                desk_board.stop(db, run)
                run.update(_owner=None, _attempt=None)
                store.save(db, wid, state)
                return True
            run.update(**result)
            if run.get("nativeRunId"):
                desk_board.finish(db, run)
            run.update(_owner=None, _attempt=None)
            run["findings"] = [item for item in run["_sealed"] if item["kind"] != "select"]
            run["_sealed"] = []
        else:
            sent = [desk_scope.selected(run, loc) for loc in receipt["locations"]]
            text, challenge = desk_tools.challenge(answer, sent, stage["by"], run,
                                                   pages=pages, coverage=receipt.get("pageCoverage"))
            record = {"kind": stage["kind"], "by": stage["by"], "text": text}
            if challenge:
                record["challenge"] = challenge
            run["_sealed"].append(record)
        for item in run.get("inquiries", []):
            if item["status"] == "sent" and item.get("requestId") == receipt["id"]:
                item.update(status="answered", answer=(body if finished else text).strip()[:4000])
        store.save(db, wid, state)
        return finished


def interrupt(root, wid, rid, attempt, error, failure=None):
    with store.transaction(root, wid, board=True) as (db, state):
        run = store.find(state["runs"], rid)
        if run.get("_attempt") != attempt:
            return
        if isinstance(failure, desk_model.Unsent) and run.get("nativeRunId"):
            desk_board.release_unsent(db, run)
            error = str(failure) or "本机请求准备失败，已释放本次预留。请检查模型设置和网络组件。"
        elif isinstance(failure, desk_model.ConflictingReceipt):
            receipt = failure.receipt
            last = run["receipts"][-1]
            last.update(usageStatus=receipt.usage_status, stopReason=receipt.stop_reason, invalid=True)
            # Keep final prose recoverable, never expose sealed member responses or execute embedded actions.
            if last["kind"] == "final" and receipt.text:
                last["partialText"] = engine.split_decisions(run, receipt.text)[0]
            error = str(failure)
        elif isinstance(failure, desk_model.Incomplete):
            last = run["receipts"][-1]
            last.update(status="completed", tokens=failure.tokens, invalid=True,
                        stopReason=failure.stop_reason, reasoningOnly=failure.reasoning_only,
                        contextUsage=failure.usage, visibleEmpty=failure.visible_empty)
            if failure.stop_reason == "length":
                last["truncated"] = True
                run["partial"] = True
            if run.get("nativeRunId"):
                desk_board.settle(db, run, last)
            error = str(failure)
            if _recover_draft(db, root, wid, run):
                store.save(db, wid, state)
                return
        store.settle_unknown(run)
        desk_board.stop(db, run)
        run.update(status="interrupted", phase="已中断，保存至上次完成的步骤",
                   error=error, _attempt=None, _owner=None)
        store.save(db, wid, state)


async def execute(root, wid, rid, attempt):
    try:
        while True:
            state = await asyncio.to_thread(store.read, root, wid)
            run = current(state, rid, attempt)
            await validate_plan(run)
            work = await asyncio.to_thread(start_step, root, wid, rid, attempt)
            if work is None:
                return
            stage, pages, prompt, model = work
            if run["practice"]:
                answer = engine.practice_result(stage, pages)
            else:
                config = generation.config_for(run, stage)
                sink = None
                if (stage["kind"] in ("draft", "final") and not run.get("toolBindings")
                        and (not run.get("_goalRevision") or run.get("_goalCloseout"))):
                    sink = partial(_save_fragment, root, wid, rid, attempt, len(run["receipts"]))
                token = desk_model.manuscript_sink.set(sink)
                try:
                    answer = await desk_model.ask(model, prompt, lambda: check(root, wid, rid, attempt),
                                                  *([config] if config else []))
                finally:
                    desk_model.manuscript_sink.reset(token)
            if await asyncio.to_thread(finish_step, root, wid, rid, attempt, stage, answer):
                return
    except asyncio.CancelledError:
        interrupt(root, wid, rid, attempt, "已停止，未自动重试。")
        raise
    except Exception as error:  # noqa: BLE001 - persist interruption for all provider adapters
        reason = error.detail if isinstance(error, HTTPException) else "模型未能完整交稿，请检查模型与本次用量。"
        await asyncio.to_thread(interrupt, root, wid, rid, attempt, reason, error)
