"""Validation and deterministic mutations for the local desk. No model or tools."""
from __future__ import annotations

from starlette.exceptions import HTTPException

from misaka.core.research import desk as research
from misaka.core.research import desk_evidence, desk_scope
from misaka.serve import desk_manuscript, desk_native, market
from misaka.serve import desk_store as store
from misaka.serve.desk_commands import Note, Plan, Revision
from misaka.serve.preferences import enforce_research


def plan_run(root, wid, state, data: Plan, db=None):
    if data.readingSelections and getattr(data, "engine", None) == "native":
        raise HTTPException(400, "原生研究模式暂不支持交接领读段落。")
    old = store.find(state["runs"], data.replacesRunId) if data.replacesRunId else None
    if old and old["status"] != "planned":
        raise HTTPException(409, "只能修改仍待批准的计划，请刷新后核对状态。")
    if not data.question.strip():
        raise HTTPException(400, "请填写研究问题。")
    if data.engine is None and "planApproval" in data.model_fields_set:
        raise HTTPException(400, "只有原生研究引擎支持设置计划批准选项。")
    native = data.engine == "native"
    if native:
        desk_native.validate_request(data)
    grants = store.freeze_materials(root, wid, state, data)
    stages = [] if native else _scoped_stages(data, grants, state)
    limits = desk_native.resolve_limits(data) if native else research.effective_limits(data.mode)
    reading_selections = [] if native else store.freeze_readings(
        root, wid, state, data, grants, db=db, driver="practice" if data.practice else "scoped")
    run = research.build_plan(
        data.model_dump(), run_id=("" if data.practice else "r_") + store.token(), workspace_id=wid,
        plan_version=old.get("planVersion", 1) + 1 if old else 1, materials=grants,
        chosen=store.freeze(state, data, grants), limits=limits, stages=stages,
    )
    if native and data._verifiedModels:
        run["nativeModels"] = data._verifiedModels
    if reading_selections:
        run["readingSelections"] = reading_selections
    if data.derivedFrom:
        parent = store.find(state["runs"], data.derivedFrom)
        if (parent["status"] not in ("done","limited") or parent["practice"] or data.practice
                or not parent.get("versions")):
            raise HTTPException(409, "来源研究不可用，请重新选择。")
        run["derivedFrom"] = parent["id"]
    if not native and not data.practice:
        run["generationSettings"] = data.generationSettings.model_dump(exclude_unset=True) if data.generationSettings else {}
        run["rolesGeneration"] = {key: value.model_dump(exclude_unset=True)
                                  for key, value in data.rolesGeneration.items()}
        if data._resolved:
            run["generationResolved"] = data._resolved
        if data._by_stage:
            run["generationByStage"] = data._by_stage
    enforce_research(wid, run)
    if not native:
        market.attach(root, wid, run, data.method)
    if old:
        run["replacesRunId"] = old["id"]
        control(root, wid, old, "revoke")
        old.update(phase="计划已被新版替代", replacedBy=run["id"])
    state["runs"].insert(0, run)
    return run


def _scoped_stages(data, grants, state):
    if data.independent and (not data.members or not data.topic.strip()):
        raise HTTPException(400, "独立初读需要指定成员和中性主题。")
    if len(set(data.members)) != len(data.members) or "总管" in data.members:
        raise HTTPException(400, "请为每位成员指定不同身份。")
    if data.mode == "deep" and len(data.members) < 2:
        raise HTTPException(400, "深度研究至少需要两位成员。")
    if data.twoReaders and (not data.independent or len(data.members) < 2 + int(data.mode == "deep")):
        raise HTTPException(400, "双人初读需要两位独立成员，深度研究另需一位复核人。")
    with_select = bool(not data.practice and (data.planVersion or data.materials) and data.independent)
    stages = research.stages(data.mode, data.members, data.independent, data.twoReaders, with_select=with_select)
    if not data.practice and len(data.question.strip()) < 2:
        raise HTTPException(400, "请补充研究问题。")
    if data.practice:
        if len(grants) != 1 or data.sourceId != state["sampleId"] or data.limit != 0 or data.model != "演示":
            raise HTTPException(400, "只有内置样例可以使用免费演示。")
        models = dict.fromkeys(data.members, "演示")
    else:
        if data.limit < len(stages):
            raise HTTPException(400, f"本计划需 {len(stages)} 次调用，请缩减步骤或明确调整上限。")
        models = data.memberModels
    if data.differentModels and (not data.twoReaders or
            models.get(data.members[0]) == models.get(data.members[1])):
        raise HTTPException(409, "计划要求两位初读成员使用不同的模型，请核对分工。")
    return stages


def version_of(run, number):
    if not 1 <= number <= len(run["versions"]) or run["versions"][number - 1]["number"] != number:
        raise HTTPException(409, "找不到所选的稿件版本。")
    return run["versions"][number - 1]


def revision(root, wid, state, run, data: Revision):
    if run["status"] not in ("done", "limited"):
        raise HTTPException(409, "研究尚未交稿，或已撤销授权。")
    source, pages = store.permitted(root, wid, run)
    version = version_of(run, data.version)
    if data.action == "adopt":
        desk_manuscript.checked_sources(run, version, source, pages)
        if data.version == 1 and store.incomplete_first(run):
            raise HTTPException(409, "本版是中断时的未完成片段，请先保存完整稿件。")
        if not version.get("paragraphs") or not desk_evidence.manuscript(version["body"]):
            raise HTTPException(409, "本版没有可采用的正文。")
        run.update(adopted=data.version, phase="作者已采用")
    elif data.action == "reread":
        desk_manuscript.reread(state, run, version, source, pages)
    else:
        desk_manuscript.edit(run, version, source, pages, data)


def inquire(state, data):
    run = store.find(state["runs"], data.runId)
    if desk_native.is_native(run):
        raise HTTPException(409, "原生研究请通过原生审批与控制流程交互。")
    grants = desk_scope.materials(run)
    sid = data.sourceId or (run["sourceId"] if len(grants) == 1 else None)
    grant = next((g for g in grants if g["sourceId"] == sid), None)
    if not grant or data.page not in store.page_numbers(grant):
        raise HTTPException(403, "追问出处必须在批准范围内。")
    if (run["practice"] or run["status"] not in ("planned", "running", "stopped", "interrupted")
            or not data.question.strip() or len(run.get("inquiries", [])) >= 12):
        raise HTTPException(409, "该研究不能接收此追问。")
    reserved = bool(run["receipts"] and run["receipts"][-1]["status"] == "reserved")
    remaining = run["stages"][len(run["_sealed"]) + int(reserved):]
    if not any(s["by"] == data.by and s["kind"] not in ("select", "cold") for s in remaining):
        raise HTTPException(409, "收件人没有待开始的普通步骤。独立初读期间请改为询问总管。")
    run.setdefault("inquiries", []).append({
        "id": store.token(), "by": data.by, "page": data.page, "question": data.question.strip(),
        "sourceId": sid, "sourceNumber": grant.get("number", 1), "status": "queued",
    })


def save_note(root, wid, state, data: Note):
    workspace, source = store.material(root, wid, data.sourceId)
    store.upsert_note(state, data, source, source.text(workspace, data.page))


def privacy(root, wid, state, data):
    store.material(root, wid, data.sourceId)
    blocked = set(state.get("localOnly", []))
    parents = state.get("layerParents", {})
    if data.localOnly:
        affected = {data.sourceId}
        # A later edition may reproduce any original page. Revoke every descendant too.
        changed = True
        while changed:
            children = {sid for sid, parent in parents.items() if parent in affected} - affected
            affected.update(children)
            changed = bool(children)
        blocked.update(affected)
        # A subsequent opt-in must not revive a reading preview issued before this withdrawal.
        revisions = state.setdefault("readingRevocations", {})
        for sid in affected:
            revisions[sid] = revisions.get(sid, 0) + 1
        for run in state["runs"]:
            if (not run["practice"] and run["status"] != "revoked"
                    and any(g["sourceId"] in affected for g in desk_scope.materials(run))):
                revoke_chain(root, wid, state, run["id"])
    else:
        if parents.get(data.sourceId) in blocked:
            raise HTTPException(403, "原版仍限本机阅读，请先核对原版权限。")
        blocked.discard(data.sourceId)
    state["localOnly"] = sorted(blocked)


def revoke_chain(root, wid, state, rid):
    # Runs are inserted newest first. Each handoff refers only to a prior delivery.
    revoked = {rid}
    for run in reversed(state["runs"]):
        if (run["id"] in revoked or run.get("_goalParent") in revoked
                or any(c.get("origin") in revoked for c in run["chosen"])):
            revoked.add(run["id"])
            control(root, wid, run, "revoke")


def control(root, wid, run, action):
    native = desk_native.is_native(run)
    if action == "close" and native:
        raise HTTPException(409, "原生研究不支持提前阶段交稿。")
    if action == "close" and (run.get("toolRequest") or run.get("extension")):
        raise HTTPException(409, "请先处理待决定的工作。")
    if action == "close":
        if run["status"] not in ("stopped", "interrupted") or not run["_sealed"]:
            raise HTTPException(409, "目前没有可提前交付的已完成步骤。")
        source, pages = store.permitted(root, wid, run)
        from misaka.core.research.desk_tools import partial_text, releasable
        if not releasable(run):
            raise HTTPException(409, "独立初读尚未收齐或暂无可交付的正文，已保留进度。")
        records = [row for row in run["_sealed"] if row["kind"] != "select"]
        draft = partial_text(records)
        questions = [r["challenge"] for r in records if r.get("challenge")]
        result = research.finalize({**run, "memberQuestions": questions}, pages, source.name, draft, complete=False)
        if not result["versions"]:
            raise HTTPException(409, "已完成的步骤中没有可交付的正文，已保留进度。")
        for version in result["versions"]:
            version.update(by="阶段稿", pending=result["pending"], sources=result["sources"])
        run.update(**result, partial=True, findings=records, memberQuestions=questions, _sealed=[], error="")
        return
    if action == "revoke":
        if run["status"] == "revoked":
            return
        store.settle_unknown(run)
        run["archived"] = [
            {k: version[k] for k in ("number", "body", "by")}
            for version in run["versions"] if version["by"] == "作者" or version["number"] == run["adopted"]
        ]
        if draft := run.pop("draft", None):
            run["archivedDraft"] = {k: draft[k] for k in ("version", "body", "review") if k in draft}
        for key in ("toolRequest", "_operation", "_toolResults", "extension", "extensions", "readingSelections",
                    "workingText"):
            run.pop(key, None)
        for receipt in run.get("receipts", []):
            receipt.pop("partialText", None)
        for stage in run.get("stages", []):
            stage.pop("extra", None)
        run.update(proposals=[], inquiries=[], canClose=False, printedPages={}, memberQuestions=[])
        if run.get("_goalParent"):
            run["question"] = "前稿授权已撤销"
        run.update(status="revoked", phase="本次材料授权已撤销", chosen=[], _sealed=[], findings=[],
                   issues=[], versions=[], sources=[], pending=[], error="", _owner=None, _attempt=None)
        return
    if action == "stop":
        if run["status"] != "running":
            raise HTTPException(409, "当前研究不在运行中。")
        store.settle_unknown(run)
        run.update(status="stopped", phase="已停止", _owner=None, _attempt=None)
        return
    if run.get("extension"):
        raise HTTPException(409,"请先决定是否接受补充取证。")
    if run.get("toolRequest"):
        raise HTTPException(409, "请先处理工具请求。")
    allowed = ("planned",) if action == "approve" else ("stopped", "interrupted")
    if run["status"] not in allowed:
        raise HTTPException(409, "计划状态已变，请核对后再操作。")
    store.permitted(root, wid, run)
    if native:
        if action == "resumeOnOpen":
            raise HTTPException(409, "原生研究不支持自动续跑，请显式恢复。")
        if action == "resume" and not run.get("nativeRunId"):
            raise HTTPException(409, "原生研究尚未登记，无法恢复。")
        if run["used"] >= run["limit"]:
            raise HTTPException(409, "调用已达到批准上限，不会自动增加。")
        phase = "正在启动原生研究" if action == "approve" else "正在恢复原生研究"
        run.update(status="running", phase=phase, error="", _owner=store.worker_identity(), _attempt=store.token())
        return
    if not run["practice"] and run["used"] >= run["limit"]:
        raise HTTPException(409, "调用已达到批准上限，不会自动增加。")
    if not run["practice"] and run["limit"] - run["used"] < len(run["stages"]) - len(run["_sealed"]):
        raise HTTPException(409, "余量不足以完成所有剩余步骤，不能再次发送。")
    run.update(status="running", phase="正在核对授权", error="", _owner=store.worker_identity(), _attempt=store.token())
