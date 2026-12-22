"""Local, version-scoped author operations inside the desk write transaction."""
from __future__ import annotations

from starlette.exceptions import HTTPException

from misaka.core.research import desk as research
from misaka.core.research import desk_evidence, desk_scope
from misaka.serve import desk_store as store


def _verify_edition(run, version):
    digest = version.get("deliveryDigest")
    if digest is not None and digest != desk_evidence.delivery_digest(run, version):
        raise HTTPException(409, "稿件版本、问题处置或来源清单不一致，请重新核对。")


def checked_sources(run, version, source, pages):
    """Never use the current version's references for an earlier manuscript."""
    _verify_edition(run, version)
    refs = version.get("sources")
    if parts := version.get("paragraphs"):
        expected = {(part["id"], int(a), int(n)) for part in parts for a, n in research.CITE.findall(part["text"])
                    if pages.get(desk_scope.key(run, int(a), int(n)), "").strip()}
        if refs is None or expected != {(r.get("paragraphId"), r.get("index", 1), r["page"]) for r in refs}:
            raise HTTPException(409, "本版的来源清单与段落引用不一致，请重新核对。")
    if refs is None:
        _, refs, _ = desk_evidence.evidence(
            run, pages, source.name, version["body"], base={}, checks=(), review="", proposal=False,
        )
    layers = {}
    for ref in refs:
        index = ref.get("index", 1)
        number = desk_scope.key(run, index, ref["page"])
        page = pages.get(number, "")
        grants = desk_scope.materials(run)
        if not 1 <= index <= len(grants):
            raise HTTPException(409, "引用的材料编号无效。")
        grant = grants[index - 1]
        if (not page or ref["version"] != grant.get("sourceVersion", source.digest)
                or ref.get("sourceId", source.id) != grant.get("sourceId", source.id)
                or index == 1 and (ref["version"] != source.digest or ref.get("sourceId", source.id) != source.id)
                or ref.get("sourceNumber", index) != index
                or grant.get("name", ref["label"]) != ref["label"]
                or not ref["quote"] or ref["quote"] not in page):
            raise HTTPException(409, "本版出处与当前获准的材料不一致，请重新核对。")
        if "layer" in ref:
            if number not in layers:
                layers[number] = desk_evidence.layer_digest(page)
            if ref["layer"] != layers[number] or page[ref["start"]:ref["end"]] != ref["quote"]:
                raise HTTPException(409, "文字层或原句位置已变，请重新核对。")
    return refs


def reread(state, run, version, source, pages):
    if any(n.get("runId") == run["id"] and n.get("runVersion") == version["number"]
           for n in state["notes"]):
        return
    refs = checked_sources(run, version, source, pages)
    if not refs:
        raise HTTPException(409, "本版尚无可定位的原句，请补充引用后带回重读。")
    links = version.get("links", [])
    cited = {desk_scope.selected(run, ref) for ref in refs}
    parent = next((item for item in run["chosen"] if desk_scope.selected(run, item) in cited), None)
    choices = [r for r in refs if desk_scope.selected(run, r) == desk_scope.selected(run, parent)] if parent else refs
    ref = next((r for r in choices if r.get("checkedBy") == "作者"), choices[0])
    grant = desk_scope.materials(run)[ref.get("index", 1) - 1]
    state["notes"].insert(0, {
        "id": store.token(), "sourceId": grant["sourceId"], "sourceVersion": grant["sourceVersion"],
        "page": ref["page"], "quote": ref["quote"], "text": version["body"], "question": run["question"],
        "parentId": parent["noteId"] if parent else None, "links": links, "runId": run["id"],
        "runVersion": version["number"], "version": 1, "firstPage": grant["first"], "lastPage": grant["last"],
        **({"ranges": grant["ranges"]} if grant.get("ranges") else {}),
        **{key: ref[key] for key in ("start", "end", "layer", "paragraphId") if key in ref},
    })


def _paragraph(version, pid):
    return store.find(version.get("paragraphs", []), pid, "找不到提案对应的原段，请核对底稿。")


def propose(run, version, data):
    _paragraph(version, data.paragraphId)
    if (data.by not in ("作者", "总管", *run["members"]) or not data.body
            or len(desk_evidence.paragraphs(data.body, {})) != 1):
        raise HTTPException(409, "请选择本次参与者，并且只提交一个段落的修改。")
    run.setdefault("proposals", []).append({
        "id": store.token(), "version": data.version, "paragraphId": data.paragraphId, "by": data.by,
        "body": data.body, "status": "open",
    })


def _reopen(run, checks, number):
    """Retain the adoption fact, but warn on exports affected by new counterevidence."""
    affected = {item["paragraphId"] for item in checks if item["relation"] == "contradict"}
    if not affected:
        return
    uncertain = False
    for old in reversed(run["versions"]):
        _verify_edition(run, old)
        parts = old.get("paragraphs", [])
        relevant = parts if uncertain else [p for p in parts if p["id"] in affected]
        if not relevant and parts:
            continue
        warning = (f"第 {number} 版补入反证，请重核相关段落。" if relevant and not uncertain
                   else "反证影响范围不明，请重核全文。")
        for part in relevant:
            if warning not in part["pending"]:
                part["pending"].append(warning)
        if warning not in old["pending"]:
            old["pending"].append(warning)
        if "deliveryDigest" in old:
            old["deliveryDigest"] = desk_evidence.delivery_digest(run, old)
        uncertain = uncertain or any(p.get("unknownLineage") for p in relevant)


def edit(run, version, source, pages, data):
    _verify_edition(run, version)
    if data.action == "propose":
        return propose(run, version, data)
    if run["versions"][-1]["number"] != data.version:
        raise HTTPException(409, "当前稿已变化，请对照后再保存。")
    draft = run.get("draft") or {}
    checks = [item.model_dump(exclude_none=True) for item in data.checks]
    issues = [item.model_dump() for item in data.issueChecks]
    review = data.review.strip()
    if data.action in ("draft", "revise", "discardDraft") and data.draftId != draft.get("id"):
        # A refresh of workspace.revision does not grant ownership of another
        # window's edits. Publishing the exact saved text cannot lose changes.
        same = (data.action == "revise" and not data.draftId and data.body == draft.get("body")
                and checks == draft.get("checks") and issues == draft.get("issueChecks")
                and review == draft.get("review"))
        if not same:
            raise HTTPException(409, "另一窗口已更新草稿。请先对照，当前输入仍可保留。")
    if data.action == "discardDraft":
        run.pop("draft", None)
        return
    body = data.body
    proposal = None
    if data.action in ("accept", "dismiss"):
        proposal = store.find(run.get("proposals", []), data.proposalId, "找不到这条建议。")
        if proposal["status"] != "open":
            raise HTTPException(409, "建议已有处置，请刷新后核对。")
        if data.action == "dismiss":
            proposal.update(status="dismissed", decidedAtVersion=data.version)
            return
        if proposal["version"] != data.version or run.get("draft"):
            raise HTTPException(409, "底稿已变化或仍有作者草稿，请先对照，不能覆盖现稿。")
        part = _paragraph(version, proposal["paragraphId"])
        body = version["body"][:part["start"]] + proposal["body"] + version["body"][part["end"]:]
    if not body or len(body) > 120000:
        raise HTTPException(409, "请检查正文是否为空或超过 120000 字。")
    if data.action == "draft":
        run["draft"] = {"id": store.token(), "version": data.version, "body": body, "review": review,
                        "checks": checks, "issueChecks": issues}
        return
    try:
        result = research.finalize(run, pages, source.name, body, complete=not run.get("partial"),
                                   author_review=review, base=version, checks=checks,
                                   issue_checks=issues, proposal=bool(proposal))
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    if not result["versions"]:
        raise HTTPException(409, "需要可编辑的稿件正文，不能仅提交路径或页码。")
    updated = result["versions"][0]
    if proposal:
        proposal.update(status="accepted", decidedAtVersion=updated["number"])
        updated["proposalId"] = proposal["id"]
    _reopen(run, checks, updated["number"])
    run["versions"].append(updated)
    run.pop("draft", None)
    if run.get("partial") or updated.get("unresolvedReceipts"):
        run["partial"] = bool(updated.get("unresolvedReceipts"))
    run.update(sources=updated["sources"], pending=updated["pending"], issues=updated["issues"],
               status=result["status"], phase="作者已修改")
