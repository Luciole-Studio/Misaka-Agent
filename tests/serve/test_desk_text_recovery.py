"""Selected notes and source pages share sources.md but only the checked page is evidence."""
from contextlib import closing
from pathlib import Path

from misaka.core.platform import cards, tasks
from misaka.core.research import adjudication, ledger, runs, verification
from misaka.serve import research_store

pytest_plugins = ["tests.serve.test_desk_native"]


def test_textual_recovery_rechecks_authorized_page(native_env, monkeypatch):
    desk, _, _, _ = native_env
    sid = desk.state["sampleId"]
    note = "作者的暂定看法，待查原稿"
    desk.do("note", sourceId=sid, page=2, quote="在册一百户", text=note)
    rid = desk.native_plan(chosen=[{"noteId": desk.state["notes"][0]["id"], "part": "text", "value": note}])
    desk.do("approve", runId=rid)
    with closing(research_store.connect()) as con:
        _, run = research_store.lookup(con, desk.root, rid)
        tid = cards.create(con, run["workspace"], "核查", "核查名册", "甲")
        runs.link_task(con, rid, tid, kind="research", node=runs.root(con, rid))
        ledger.ingest_report(con, run, tasks.get(con, tid), {"findings": [
            {"text": "名册所列为登记户，不能推出全部灾户数。", "claim_type": "interpretation",
             "source_file": "sources.md", "quote": "九月造本地赈粮名册，在册一百户。"},
            {"text": "手稿已经证明全县皆已登记。", "claim_type": "fact", "source_file": "sources.md", "quote": note},
        ]})
        checks = verification.verify(con, run, "待核稿。")
        result = adjudication.limited(checks, [{"message": "另有问题待核。"}])
        assert "名册所列为登记户" in result and "[1:2]" in result
        assert "全县皆已登记" not in result and note not in result
        assert "名册所列为登记户" not in adjudication.limited(
            checks, [{"code": "member_correction_missing", "message": "异议尚未修正。"}])
        brief = Path(run["workspace"]) / "planning.md"
        brief.write_text("只供拟定计划的摘要", encoding="utf8")
        con.execute("UPDATE desktop_studies SET desk_digest=? WHERE run_id=?",
                    (research_store.excerpt_digest(run["workspace"]), rid))
        limited = verification.verify(con, run, "待核稿。")
        assert any(q.get("desk_page") == "1:2" for q in limited["located_quotes"])
        assert "九月造本地赈粮名册，在册一百户。」[1:2]" in adjudication.limited(
            limited, [{"code":"numeric_change","message":"新增数字待查"}])
        assert all(note not in q["quote"] for q in limited["located_quotes"])
        with monkeypatch.context() as scoped:
            source = Path(run["workspace"]) / "sources.md"
            scoped.setattr(verification, "scope_paths", lambda *_: frozenset({source}))
            bounded = verification.verify(con, run, "原始卡片只许查阅指定摘录。")
            assert [q["desk_page"] for q in bounded["located_quotes"]] == ["1:2"]
            assert not bounded["supported_claims"]
            scoped.setattr(verification, "scope_paths", lambda *_: frozenset({brief}))
            denied = verification.verify(con, run, "无原文授权。")
            assert not denied["located_quotes"]
        brief.write_text("变更的摘要", encoding="utf8")
        changed = verification.verify(con, run, "待核稿。")
        assert not changed["located_quotes"] and not changed["supported_claims"]
        brief.write_text("只供拟定计划的摘要", encoding="utf8")
        desk.do("revoke", runId=rid)
        assert not verification.verify(con, run, "待核稿。").get("supported_claims")
