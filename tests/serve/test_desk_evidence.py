"""Desk delivery contracts, exercised without a provider or the user's files."""
from __future__ import annotations

import base64
from io import BytesIO
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from docx import Document
from starlette.exceptions import HTTPException
from test_desk import Desk, browser

from misaka.core.research import desk as engine
from misaka.serve import desk_manuscript, wordcopy


def deliver(pages, body, **options):
    run = {"sourceId": "book", "sourceVersion": "甲版", "practice": False, "receipts": [],
           "issues": [], "chosen": [], "versions": []}
    return engine.finalize(run, pages, "初版", body, complete=True, **options)


@pytest.mark.parametrize("suffix", ["", "后记。" * 1400], ids=["page-end", "page-middle"])
def test_late_qualifier_has_exact_layer_and_sentence_not_page_prefix(suffix):
    quote = "附注　外来流民因无本地户籍，不入领粮名册。"
    page = "𠮷卷序。" * 1100 + quote + suffix
    result = deliver({7: page}, "外来流民不入领粮名册 [1:7]。")
    ref = result["sources"][0]
    assert ref["quote"] == quote
    assert ref["start"] == page.index(quote) and page[ref["start"]:ref["end"]] == quote
    assert page[:ref["start"]].endswith(ref["before"]) and ref["before"]
    assert page[ref["end"]:].startswith(ref["after"]) and bool(ref["after"]) == bool(suffix)
    assert ref["layer"] and ref["version"] == "甲版"
    assert ref["relation"] == "pending" and not ref["verified"]
    assert result["status"] == "limited"
    assert result["versions"][0]["paragraphs"][0]["id"] == ref["paragraphId"]


def test_same_page_opposite_sentences_need_a_judgment():
    page = "娜拉说要留下。娜拉并没有留下。"
    result = deliver({1: page}, "娜拉留下 [1:1]。")
    assert result["status"] == "limited"
    assert {r["quote"] for r in result["sources"]} == {"娜拉说要留下。", "娜拉并没有留下。"}
    assert not any(r["verified"] for r in result["sources"])


@pytest.mark.parametrize("body", ["", "[1:1]", r"C:\Reports\result.docx", "研究稿.md [1:1]",
                                  "[打开交付稿](reports/copy.docx)", "## 题名 [1:1]"])
def test_a_path_or_citation_is_not_a_manuscript(body):
    result = deliver({1: "甲。"}, body)
    assert result["status"] == "limited" and not result["versions"]


@pytest.fixture
def manuscript(tmp_path):
    with browser(tmp_path / "稿件") as client:
        d = Desk(client)
        d.do("sample")
        rid = d.plan()
        d.do("approve", runId=rid)
        assert d.finish(rid)["status"] == "done"
        yield d


def check(pid, page, quote, relation="support", **extra):
    return dict(paragraphId=pid, page=page, quote=quote, relation=relation,
                reason="已对照原簿中的入册条件。", **extra)


def export(d, version):
    response = d.client.post(d.path + "/export", json={
        "revision": d.state["revision"], "runId": d.run["id"], "version": version,
    })
    assert response.status_code == 200, response.text
    return base64.b64decode(response.json()["content"])


def test_draft_and_late_suggestions_cannot_replace_author_paragraph(manuscript):
    d = manuscript
    rid = d.run["id"]
    original = d.run["versions"][0]["body"]
    body = original + "\n\n作者复核过分母 [1:5]。"
    d.do("revise", runId=rid, version=1, body=body)
    pid = d.run["versions"][-1]["paragraphs"][2]["id"]
    edit = body.replace("复核过分母", "手写的第三段")
    d.do("draft", runId=rid, version=2, body=edit)
    d = Desk(d.client, d.id)
    assert d.run["draft"]["body"] == edit
    second = d.message("revise", runId=rid, version=2, body="旧窗口")
    suggestion = {"runId": rid, "version": 2, "paragraphId": pid, "by": "作者", "body": "建议改成 [1:5]。"}
    d.do("propose", **suggestion)
    proposal = d.run["proposals"][0]["id"]
    assert d.client.post(d.path, json=second).status_code == 409
    d.do("accept", runId=rid, version=2, proposalId=proposal, code=409)
    assert d.run["draft"]["body"] == edit and d.run["versions"][-1]["body"] == body
    d.do("revise", runId=rid, version=2, body=edit)
    assert not d.run.get("draft")
    d.do("propose", **{**suggestion, "body": "另一条旧建议"})
    d.do("accept", runId=rid, version=3, proposalId=proposal, code=409)
    assert d.run["versions"][-1]["body"] == edit
    d.do("dismiss", runId=rid, version=3, proposalId=proposal)
    d.do("propose", **{**suggestion, "version": 3})
    current = next(p for p in d.run["proposals"] if p["version"] == 3)
    d.do("accept", runId=rid, version=3, proposalId=current["id"])
    assert d.run["versions"][-1]["body"] == original + "\n\n建议改成 [1:5]。"
    assert d.run["versions"][-2]["body"] == edit
    assert d.run["versions"][-1]["pending"]


def test_correction_reopens_only_dependent_paragraph_and_marks_old_export(manuscript):
    d = manuscript
    rid = d.run["id"]
    v1 = d.run["versions"][0]
    pid = v1["paragraphs"][1]["id"]
    d.do("adopt", runId=rid, version=1)
    change = check(pid, 5, "不入领粮名册", "contradict")
    d.do("revise", runId=rid, version=1, body=v1["body"], checks=[change])
    assert d.run["adopted"] == 1 and d.run["status"] == "limited"
    for version in d.run["versions"]:
        first, second = version["paragraphs"]
        assert not first["pending"] and second["pending"]
        assert version["pending"]
    paragraphs = Document(BytesIO(export(d, 1))).paragraphs
    text = "\n".join(p.text for p in paragraphs)
    assert "作者已采用" in text and "反证" in text and "待核事项" in text
    d.do("adopt", runId=rid, version=2)
    assert d.run["adopted"] == 2 and d.run["versions"][1]["pending"]
    d.do("revise", runId=rid, version=2, body=v1["body"], review="忽略全部待核")
    assert d.run["pending"]


def test_wrong_page_repair_and_changing_certainty_invalidate_only_edited_checks(manuscript):
    d = manuscript
    rid = d.run["id"]
    v1 = d.run["versions"][0]
    pid = v1["paragraphs"][1]["id"]
    wrong = "外地户或许不入册 [1:3]。"
    body = v1["paragraphs"][0]["text"] + "\n\n" + wrong
    d.do("revise", runId=rid, version=1, body=body, checks=[check(pid, 3, "流民")], code=409)
    d.do("revise", runId=rid, version=1, body=body, checks=[check(pid, 5, "流民")], code=409)
    fixed = body.replace("或许不入册 [1:3]", "或许不入册 [1:5]")
    d.do("revise", runId=rid, version=1, body=fixed, checks=[check(pid, 5, "外来流民", start=0)], code=409)
    d.do("revise", runId=rid, version=1, body=fixed, checks=[check(pid, 5, "外来流民")])
    assert not d.run["pending"]
    d.do("adopt", runId=rid, version=2)
    d.do("reread", runId=rid, version=2)
    d.do("reread", runId=rid, version=2)
    assert len(d.state["notes"]) == 1 and d.state["notes"][0]["runVersion"] == 2
    d.do("revise", runId=rid, version=2, body=fixed.replace("或许", "必然"))
    first, second = d.run["versions"][-1]["paragraphs"]
    assert not first["pending"] and second["pending"] and d.run["adopted"] == 2
    d.do("adopt", runId=rid, version=3)
    assert d.run["adopted"] == 3 and d.run["pending"]


def test_real_docx_retains_only_selected_version_checks_and_native_parts(manuscript, tmp_path):
    d = manuscript
    rid = d.run["id"]
    for version, value in [(2, "90%"), (3, "80%")]:
        body = (f"该稿另列 −{value} 户 [1:5]。[^校]\n\n项目 | 比例\n---|---\n领取 | {value}\n\n"
                "[^校]: 另册口径，须查原簿。")
        d.do("revise", runId=rid, version=version - 1, body=body)
        if version == 2:
            base = d.run["versions"][-1]["paragraphs"][0]["id"]
    d.do("revise", runId=rid, version=3, body=body, checks=[check(base, 5, "外来流民", "indirect")])
    for version, value, other in [(2, "90%", "80%"), (4, "80%", "90%")]:
        path = tmp_path / f"稿件{version}.docx"
        path.write_bytes(export(d, version))
        copy = Document(path)
        text = "\n".join(p.text for p in copy.paragraphs)
        assert "−" + value + " 户" in text and other not in text
        assert copy.tables[0].cell(1, 1).text == value
        with ZipFile(path) as package:
            assert "另册口径" in package.read("word/footnotes.xml").decode()
        if version == 4:
            assert "转引" in text and "已对照原簿" in text and "草稿" in text
            assert "外来流民" in text and "第 5 页" in text


def test_checks_cannot_conflate_opposing_claims_or_count_the_same_source_twice():
    page = "娜拉说要留下。娜拉并没有留下。"
    body = "娜拉说要留下 [1:1]。娜拉并没有留下 [1:1]。"
    base = deliver({1: page}, body)["versions"][0]
    part = base["paragraphs"][0]
    assert len(part["claims"]) == 2
    assert {c["id"] for c in part["claims"]} == {key for r in base["sources"] for key in r["claimIds"]}
    a = check(part["id"], 1, "娜拉说要留下。")
    b = check(part["id"], 1, "娜拉并没有留下。", "contradict")
    first = deliver({1: page}, body, base=base, checks=[a])
    assert first["pending"] and len(first["sources"]) == 2
    both = deliver({1: page}, body, base=first["versions"][0], checks=[b])
    assert both["pending"] and {r["relation"] for r in both["sources"]} == {"support", "contradict"}
    copied = deliver({1: page}, body, base=base, checks=[
        {**a, "relation": "same_source"}, {**b, "relation": "indirect"},
    ])
    assert copied["pending"] and "同源" in str(copied["pending"])


def test_identical_quotes_require_exact_offsets_and_layer_pin():
    page, quote = "甲。该项待查。乙。该项待查。", "该项待查。"
    body = "这项待查 [1:1]。"
    base = deliver({1: page}, body)["versions"][0]
    data = check(base["paragraphs"][0]["id"], 1, quote)
    with pytest.raises(ValueError, match="多次"):
        deliver({1: page}, body, base=base, checks=[data])
    current = deliver({1: page}, body, base=base, checks=[{**data, "start": page.rindex(quote)}])
    assert not current["pending"]
    assert current["sources"][0]["before"].endswith("乙。")
    source = SimpleNamespace(id="book", digest="甲版", name="初版")
    with pytest.raises(HTTPException, match="文字层"):
        desk_manuscript.checked_sources({}, current["versions"][0], source, {1: page + "校补。"})
    source.digest = "乙版"
    with pytest.raises(HTTPException, match="不一致"):
        desk_manuscript.checked_sources({}, current["versions"][0], source, {1: page})


def test_review_note_cannot_silently_settle_multiple_questions():
    body, pages = "核验表一 [1:1]", {1: "表一。"}
    base = deliver(pages, body)["versions"][0]
    base["issues"] = [{"question": f"第 {i} 条", "decision": "待核", "reason": "未答"} for i in range(1, 12)]
    for i in range(11):
        if i not in (3, 7):
            base["issues"][i]["decision"] = "保留"
    still = deliver(pages, body, base=base, author_review="均应核查")
    assert sum("交接问题" in p for p in still["pending"]) == 2
    fixed = deliver(pages, body, base=base, issue_checks=[
        {"index": i, "decision": "修订", "reason": f"补入原句 {i}"} for i in (4, 8)
    ])
    assert not any("交接问题" in p for p in fixed["pending"])
    assert [i for i, pair in enumerate(zip(base["issues"], fixed["issues"]), 1) if pair[0] != pair[1]] == [4, 8]


def test_only_one_supported_receipt_per_question_and_no_cross_edition_inheritance():
    run = {"sourceId": "book", "sourceVersion": "甲版", "practice": False, "receipts": [],
           "issues": [], "chosen": [{"part": "question", "value": f"疑问{i}", "page": 1} for i in range(1, 5)]}
    pages = {1: "原表只列在册户。"}
    text = ('只列在册户 [1:1]。\nMISAKA_DECISIONS ['
            '{"index":1,"decision":"修订","reason":"已处理"},'
            '{"index":2,"decision":"修订","reason":"补入原表 [1:1]。"},'
            '{"index":2,"decision":"保留","reason":"仍按旧口径。"},'
            '{"index":3,"decision":"保留","reason":"另一版本 [2:1]。"},'
            '{"index":4,"decision":"修订","reason":"按原表限定在册户 [1:1]。"}]')
    body, decisions = engine.split_decisions(run, text)
    first = engine.finalize(run, pages, "初版", body, decisions=decisions, complete=True)["versions"][0]
    assert [r["decision"] for r in first["issues"]] == ["待核"] * 3 + ["修订"]
    run["issues"] = first["issues"]
    fixed = engine.finalize(run, pages, "初版", body, base=first, complete=True, issue_checks=[
        {"index": 1, "decision": "暂不采纳", "reason": "登记总体外没有资料 [1:1]。"},
    ])["versions"][0]
    assert fixed["issues"][1:] == first["issues"][1:]
    changed = engine.finalize(run, pages, "初版", "全县都在册 [1:1]。", base=fixed, complete=True)
    assert all(row["decision"] == "待核" for row in changed["issues"])
    assert fixed["issues"][0]["decision"] == "暂不采纳"
    for reason in ("已处理", "反例见 [1:99]。"):
        with pytest.raises(ValueError, match="理由|出处"):
            engine.finalize(run, pages, "初版", body, base=fixed, complete=True, issue_checks=[
                {"index": 3, "decision": "修订", "reason": reason},
            ])


@pytest.mark.parametrize("key", ["body", "issues", "pending", "sources"])
def test_changed_author_copy_cannot_be_exported_under_an_old_receipt(key):
    pages = {1: "原表只列在册户。"}
    version = deliver(pages, "只列在册户 [1:1]。")["versions"][0]
    source = SimpleNamespace(id="book", digest="甲版", name="初版")
    run = {"sourceId": "book", "sourceVersion": "甲版"}
    desk_manuscript.checked_sources(run, version, source, pages)
    version[key] = {"body": "全县都在册 [1:1]。", "issues": [{"decision": "修订"}],
                    "pending": [], "sources": []}[key]
    with pytest.raises(HTTPException, match="版本"):
        desk_manuscript.checked_sources(run, version, source, pages)


def test_draft_has_its_own_revision_after_other_window_refreshes(manuscript):
    d = manuscript
    rid = d.run["id"]
    d.do("draft", runId=rid, version=1, body="先写一半")
    first = d.run["draft"]["id"]
    d.do("draft", runId=rid, version=1, draftId=first, body="另一窗口续写")
    latest = d.run["draft"]["id"]
    assert latest != first
    d.do("draft", runId=rid, version=1, draftId=first, body="旧窗口", code=409)
    d.do("revise", runId=rid, version=1, draftId=first, body="旧窗口", code=409)
    d.do("discardDraft", runId=rid, version=1, draftId=first, code=409)
    assert d.run["draft"]["body"] == "另一窗口续写"
    d.do("discardDraft", runId=rid, version=1, draftId=latest)
    assert not d.run.get("draft") and len(d.run["versions"]) == 1


def test_failed_or_corrupt_word_copy_never_changes_adoption_or_original(manuscript, monkeypatch):
    from misaka.serve import desk_store

    d = manuscript
    d.do("adopt", runId=d.run["id"], version=1)
    before = d.read()
    workspace, source = desk_store.material(d.client.app.state.root, d.id, d.run["sourceId"])
    path = source.path(workspace)
    original = path.read_bytes()
    real = wordcopy.render_docx

    def interrupted(**kwargs):
        raise OSError("interrupted")

    def lost_fact(**kwargs):
        kwargs["body"] = kwargs["body"].replace("90%", "80%")
        return real(**kwargs)

    for broken in (interrupted, lost_fact):
        monkeypatch.setattr(wordcopy, "render_docx", broken)
        response = d.client.post(d.path + "/export", json={
            "revision": before["revision"], "runId": d.run["id"], "version": 1,
        })
        assert response.status_code == 409
        assert d.read() == before and path.read_bytes() == original


def test_multiple_claims_need_their_own_direct_support():
    page = "甲村设粥厂。乙乡另有盐仓。"
    body = "甲村设粥厂 [1:1]。乙乡另有盐仓 [1:1]。"
    base = deliver({1: page}, body)["versions"][0]
    part = base["paragraphs"][0]
    assert all(len(r["claimIds"]) == 1 for r in base["sources"])
    checks = [check(part["id"], 1, "甲村设粥厂。"), check(part["id"], 1, "乙乡另有盐仓。", "indirect")]
    first = deliver({1: page}, body, base=base, checks=checks)
    assert first["pending"]
    both = deliver({1: page}, body, base=first["versions"][0], checks=[{**checks[1], "relation": "support"}])
    assert not both["pending"]


def test_reread_uses_frozen_note_and_author_selected_sentence_across_gaps(manuscript):
    d = manuscript
    sid = d.state["sampleId"]
    d.do("note", sourceId=sid, page=5, quote="外来流民", question="分母是否准确？", text="不交接的私注")
    saved = d.state["notes"][0]
    ranges = [{"first": 2, "last": 3}, {"first": 5, "last": 6}]
    rid = d.plan(first=2, last=6, ranges=ranges,
                 chosen=[{"part": "question", "noteId": saved["id"], "value": saved["question"]}])
    d.do("note", noteId=saved["id"], sourceId=sid, page=5, quote="外来流民", question="另一个问题")
    d.do("approve", runId=rid)
    v1 = d.finish(rid)["versions"][0]
    pid = v1["paragraphs"][1]["id"]
    d.do("revise", runId=rid, version=1, body=v1["body"], checks=[check(pid, 5, "不入领粮名册")])
    d.do("reread", runId=rid, version=2)
    d.do("reread", runId=rid, version=2)
    back, parent = d.state["notes"]
    assert back["parentId"] == saved["id"] and back["links"][0]["noteVersion"] == 1
    assert back["links"][0]["paragraphIds"] == [pid] and back["ranges"] == ranges
    assert back["quote"] == "不入领粮名册"
    assert engine.SAMPLE[4][back["start"]:back["end"]] == back["quote"]
    assert parent["question"] == "另一个问题" and parent["version"] == 2
    assert not d.run["used"]


def test_ambiguous_split_carries_a_warning_back_to_the_adopted_text(manuscript):
    d = manuscript
    rid = d.run["id"]
    d.do("adopt", runId=rid, version=1)
    merged = "资料同列一页，须核对入册范围 [1:5]。"
    d.do("revise", runId=rid, version=1, body=merged)
    pid = d.run["versions"][-1]["paragraphs"][0]["id"]
    d.do("revise", runId=rid, version=2, body=merged, checks=[check(pid, 5, "外来流民", "contradict")])
    old = d.run["versions"][0]
    assert d.run["adopted"] == 1 and "影响范围不明" in str(old["pending"])
    assert all(part["pending"] for part in old["paragraphs"])


def test_missing_snapshot_evidence_cannot_borrow_from_newer_edition():
    pages = {1: "作者对照第一页。", 2: "补查第二页。"}
    first = deliver(pages, "作者对照第一页 [1:1]。补查第二页 [1:2]。")["versions"][0]
    run = {"sourceId": "book", "sourceVersion": "甲版", "practice": False, "sources": first["sources"]}
    source = SimpleNamespace(id="book", digest="甲版", name="初版")
    missing = {**first, "sources": first["sources"][:1]}
    with pytest.raises(HTTPException, match="来源清单"):
        desk_manuscript.checked_sources(run, missing, source, pages)
    legacy = {"number": 1, "body": "另查补页 [1:2]。"}
    refs = desk_manuscript.checked_sources(run, legacy, source, pages)
    assert [row["page"] for row in refs] == [2] and not refs[0]["verified"]


def test_procedural_self_check_does_not_verify_a_new_unsupported_claim():
    pages = {1: "乙村不在本次名册。"}
    first = deliver(pages, "错页 [1:9]。")["versions"][0]
    edited = deliver(pages, "作者核对后认为乙村必然在名册中 [1:1]。", base=first, author_review="已经看过。")
    assert edited["pending"] and not edited["sources"][0]["verified"]


@pytest.mark.parametrize("body", [
    "全县所有灾户都获得救济。登记在册共一百户 [1:1]。",
    "登记在册共一百户。[1:1] 全县所有灾户都获得救济。",
    "登记在册共一百户 [1:1]。\n全县所有灾户都获得救济。",
])
def test_unlinked_sentence_cannot_borrow_a_checked_neighbour(body):
    pages = {1: "登记在册共一百户。"}
    base = deliver(pages, body)["versions"][0]
    pid = base["paragraphs"][0]["id"]
    updated = deliver(pages, body, base=base, checks=[check(pid, 1, pages[1])])
    assert updated["status"] == "limited"
    claims = updated["versions"][0]["paragraphs"][0]["claims"]
    assert len(claims) == 2
    assert all(body[c["start"]:c["end"]] == c["text"] for c in claims)
    orphan, = [c for c in claims if not c["pages"]]
    assert "全县所有灾户" in orphan["text"] and "全县所有灾户" in str(updated["pending"])
    assert orphan["id"] not in updated["sources"][0]["claimIds"]


@pytest.mark.parametrize("first,second,claim,stronger", [
    ("娜拉说要留下。", "娜拉并没有留下。", "娜拉留下", "娜拉必然留下"),
    ("登记在册共一百户。", "登记在册共二百户。", "登记在册共一百户", "登记在册确定共一百户"),
])
@pytest.mark.parametrize("classified", [False, True])
def test_edited_sentence_and_one_support_cannot_erase_same_page_objections(first, second, claim, stronger, classified):
    pages = {1: first + second}
    body = claim + " [1:1]。"
    base = deliver(pages, body)["versions"][0]
    pid = base["paragraphs"][0]["id"]
    support = check(pid, 1, first)
    checks = [support] + ([check(pid, 1, second, "contradict")] if classified else [])
    reviewed = deliver(pages, body, base=base, checks=checks)
    assert reviewed["status"] == "limited"
    result = deliver(pages, stronger + " [1:1]。", base=reviewed["versions"][0], checks=[support])
    assert result["status"] == "limited" and result["pending"]
    retained, = [r for r in result["sources"] if r["quote"] == second]
    assert retained["relation"] == ("contradict" if classified else "pending")
    assert retained["verified"] is False and retained["start"] == len(first)
    assert reviewed["sources"][-1]["verified"] is True


def test_fixed_lesson_can_be_reopened_but_does_not_certify_a_new_uncited_conclusion(manuscript):
    d = manuscript
    base = d.run["versions"][-1]
    updated = base["body"] + "\n\n作者复核过分母 [1:5]。"
    d.do("revise", runId=d.run["id"], version=1, body=updated)
    d.do("adopt", runId=d.run["id"], version=2)
    d.do("revise", runId=d.run["id"], version=2, body=updated + "全县都领到了。")
    assert "全县都领到了" in str(d.run["pending"])


def test_saved_copy_and_reread_use_imported_page_end_after_author_repairs_interpretation(tmp_path, monkeypatch):
    from misaka.serve import desk_model

    calls = []

    async def inspect():
        return SimpleNamespace(configured=True, coordinatorModel="local/test", sisters=[], sisterModels={})

    async def ask(model, prompt, validate):
        validate()
        calls.append(prompt)
        return "渡口的客船停运了 [1:1]。"

    monkeypatch.setattr(desk_model, "inspect_setup", inspect)
    monkeypatch.setattr(desk_model, "ask", ask)
    qualifier = "十一月补注，渡口的客船并未停运。"
    raw = "县档案月报。" * 80 + qualifier
    with browser(tmp_path / "渡口") as client:
        d = Desk(client)
        response = client.post(f"/api/v1/workspaces/{d.id}/materials", params={"name": "渡口.txt"},
                               content=raw.encode())
        assert response.is_success, response.text
        sid = response.json()["id"]
        rid = d.plan(sourceId=sid, first=1, last=1, question="客船是否停运？",
                     practice=False, limit=1, model="local/test")
        d.do("approve", runId=rid)
        v1 = d.finish(rid)["versions"][0]
        ref, = v1["sources"]
        assert v1["pending"] and ref["quote"] == qualifier and ref["start"] > 350
        d.do("adopt", runId=rid, version=1)
        assert d.run["adopted"] == 1 and d.run["pending"]
        fixed = "十一月补注指出客船并未停运 [1:1]。"
        d.do("revise", runId=rid, version=1, body=fixed, checks=[{
            **check(ref["paragraphId"], 1, qualifier), "reason": "订正漏掉的否定词。",
        }])
        d.do("adopt", runId=rid, version=2)
        d.do("reread", runId=rid, version=2)
        assert d.state["notes"][0]["quote"] == qualifier
        path = tmp_path / "更正稿.docx"
        path.write_bytes(export(d, 2))
        text = "\n".join(p.text for p in Document(path).paragraphs)
        assert fixed in text and qualifier in text and "订正漏掉的否定词。" in text
        assert "作者已采用" in text and "草稿" not in text and len(calls) == 1


def test_issue_reply_updates_only_selected_items_and_keeps_prior_version():
    pages = {1: "原表只列在册户。"}
    body = "只列在册户 [1:1]。"
    base = deliver(pages, body)["versions"][0]
    base["issues"] = [{"question": f"第 {i} 条", "decision": "待核", "reason": "未答"} for i in range(1, 12)]
    for i, item in enumerate(base["issues"], 1):
        if i not in (4, 8):
            item["decision"] = "保留"
    before = [dict(item) for item in base["issues"]]
    digest = base["deliveryDigest"]
    newer = deliver(pages, body, base=base, issue_checks=[
        {"index": i, "decision": "修订", "reason": f"补入原句 {i} [1:1]。"} for i in (4, 8)
    ])["versions"][0]
    assert base["issues"] == before and base["deliveryDigest"] == digest
    assert [i for i, (old, new) in enumerate(zip(base["issues"], newer["issues"]), 1) if old != new] == [4, 8]
    assert all(row["decision"] == "修订" for row in newer["issues"][3:4] + newer["issues"][7:8])
    assert newer["deliveryDigest"] != digest and newer["baseVersion"] == base["number"]


def test_ranked_page_is_complete_and_offsets_survive():
    from misaka.core.research.desk_evidence import candidate_page
    page = "".join(f"春期入学登记{i}人。" for i in range(26)) + "附注：实为人次。"
    offset, seen = 0, []
    while offset is not None:
        view = candidate_page(page, "春期入学登记", offset)
        assert len(view["items"]) <= 12
        for row in view["items"]:
            assert page[row["start"]:row["end"]] == row["quote"]
            seen.append(row["quote"])
        offset = view["nextOffset"]
    assert len(set(seen)) == 27 and "附注：实为人次。" in seen


def test_candidate_access_is_scoped_to_cited_edition(manuscript):
    d = manuscript
    ref = d.run["versions"][0]["sources"][0]
    query = {"runId": d.run["id"], "paragraphId": ref["paragraphId"], "sourceNumber": ref["sourceNumber"],
                 "page": ref["page"], "offset": 0, "version": 1}
    path = d.path + "/candidates"
    assert d.client.get(path, params=query).json()["items"]
    assert d.client.get(path, params={**query, "paragraphId":"unknown"}).status_code == 404
    d.do("revoke", runId=d.run["id"])
    assert d.client.get(path, params=query).status_code == 409


def test_nonclaims_are_not_citation_tasks():
    text = "## 统计\n\n| 登记年月 | 人数 |\n| --- | --- |\n| 九月 | 120 [1:1] |\n\n下文分两部分讨论。"
    version = deliver({1:"九月 120 人。"}, text)["versions"][0]
    assert not any("未关联原文" in note for note in version["pending"])
    assert version["body"] == text
