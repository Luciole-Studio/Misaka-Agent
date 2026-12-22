"""Publication follows settled review identities and verified material versions."""

import json
from types import SimpleNamespace

import pytest
import test_research_long_artifacts as artifacts

from misaka.core.research import drafts, modes, report, runs, verification

lab = artifacts.lab


def plain(lab, monkeypatch):
    con, run = lab.con, lab.run
    monkeypatch.setattr(modes, "is_standard", lambda run: True)
    runs.write_text(
        con,
        run["id"],
        "synthesis",
        "Answer",
        "local-answer.md",
        "One answer.\n",
        branch_id=lab.root["id"],
    )
    return report.prepare(con, run, artifacts.CFG, SimpleNamespace())


def test_no_extra_stages_on_simple_answer(lab, monkeypatch):
    draft = plain(lab, monkeypatch)
    assert runs.artifact_text(draft) == "One answer.\n"
    assert not runs.artifacts(lab.con, lab.run["id"], kind="survey")
    answer = artifacts._adjudicate(
        lab, None, lambda *_: pytest.fail("No model should be invoked")
    )
    assert answer["quality"] == "limited" and answer["review_task_id"] is None
    assert answer["content"].startswith("One answer.")
    assert report.prepare(lab.con, lab.run, {}, None)["id"] == draft["id"]
    assert artifacts._adjudicate(lab, None, None)["artifact"] == answer["artifact"]


def test_unavailable_review_is_disclosed(lab, monkeypatch):
    draft = plain(lab, monkeypatch)
    monkeypatch.setattr(modes, "review_risks", lambda *_: ["ocr"])
    assert "ocr" in report.review_risks(lab.con, lab.run, draft)
    answer = artifacts._adjudicate(lab, None, None)
    assert answer["quality"] == "limited" and "独立" in answer["content"]


def test_persistent_issues_are_withdrawn_after_two_repairs(lab, monkeypatch):
    plain(lab, monkeypatch)
    issue = {"code": "mismatch", "severity": "error", "message": "Wrong sign."}
    monkeypatch.setattr(
        verification,
        "verify",
        lambda *_, **kw: {
            "quality": "needs_revision",
            "issues": [issue],
            "risks": [],
            "sources": [],
            "calculations": [],
            "corrections": [],
        },
    )
    calls = []

    def write(prompt, send):
        assert "Wrong sign." in prompt
        calls.append(len(calls))
        send("test", markdown="Unsupported answer.")
        return None, "done", None

    answer = artifacts._adjudicate(lab, None, write)
    assert len(calls) == 2 and answer["quality"] == "limited"
    assert "Unsupported" not in answer["content"] and "撤回" in answer["content"]
    assert artifacts._adjudicate(lab, None, None)["artifact"] == answer["artifact"]


def test_resolutions_bound_to_submission_and_edits(lab, monkeypatch):
    tid, _ = artifacts._reviewed(lab)
    receipt = report.review_receipt

    def with_issue(*args):
        value = receipt(*args)
        value["issues"] = [
            {
                "question": "Verify samples",
                "rationale": "Check page 2",
                "material": True,
            }
        ]
        return value

    monkeypatch.setattr(report, "review_receipt", with_issue)
    original = "Initial article reviewing the evidence.\n"

    def write(prompt, send):
        assert drafts.digest(original) in prompt
        result = send(
            "test",
            base_sha256=drafts.digest(original),
            edits=[{"before": "Initial", "after": "Revised"}],
            base_version=0,
            final=True,
            resolutions=[
                {"issue": 1, "decision": "reject", "reason": "Checked original."}
            ],
        )
        assert result["terminate"] is True
        return None, "done", None

    result = artifacts._adjudicate(lab, tid, write)
    meta = json.loads(runs.artifact(lab.con, result["artifact"])["metadata_json"])
    assert (
        result["content"].startswith("Revised")
        and "Verify samples" in result["content"]
    )
    assert meta["resolutions"][0]["submission_id"] == meta["review_submission_id"]
    assert meta["resolutions"][0]["task_id"] == tid


def test_deep_requires_real_reviewer(lab):
    artifacts._reviewed(lab)
    with pytest.raises(ValueError):
        artifacts._adjudicate(lab, None, None)


async def test_invalid_inline_values_do_not_pollute_final_evidence(lab):
    task = await artifacts._card(lab)
    part, _, _, _ = artifacts._claim(lab, lab.con, task, "try")
    tool = artifacts._tool(part.tools, "misaka_card_note")
    finding = {
        "text": "Net change",
        "claim_type": "calculation",
        "calculation": '{"op":"difference","values":[5.9,6.2],"expected":0.3,"tolerance":0.001}',
    }
    with pytest.raises(ValueError, match=r"findings\[0\].*-0.3"):
        await tool.execute(
            "n", {"text": "working", "findings": [finding]}, None, None, None
        )
    assert not lab.con.execute(
        "select id from events where kind='card_evidence' and task_id=?", (task,)
    ).fetchone()
    finding["calculation"] = finding["calculation"].replace(
        '"expected":0.3', '"expected":-0.3'
    )
    await tool.execute(
        "n2", {"text": "checked", "findings": [finding]}, None, None, None
    )
    assert (
        lab.con.execute(
            "select count(*) from events where kind='card_evidence' and task_id=?",
            (task,),
        ).fetchone()[0]
        == 1
    )


async def test_wrong_source_span_correctable_on_card_before_submission(lab):
    from pathlib import Path

    task = await artifacts._card(lab)
    part, _, _, _ = artifacts._claim(lab, lab.con, task, "try")
    tool = artifacts._tool(part.tools, "misaka_card_note")
    path = Path(lab.run["workspace"]) / "sources" / "report.txt"
    path.parent.mkdir(exist_ok=True)
    path.write_text("One\ntwo\n", encoding="utf8")
    row = {"text": "B", "source_file": "sources/report.txt#L4", "quote": "two"}
    with pytest.raises(ValueError, match="invalid_lines"):
        await tool.execute(
            "n", {"text": "working", "findings": [row]}, None, None, None
        )
    row["source_file"] = "sources/report.txt#L1"
    with pytest.raises(ValueError, match="quote_mismatch"):
        await tool.execute(
            "n2", {"text": "working", "findings": [row]}, None, None, None
        )
    row["source_file"] = "sources/report.txt#L2"
    await tool.execute("n3", {"text": "checked", "findings": [row]}, None, None, None)


def test_only_the_candidate_tool_can_write_during_adjudication():
    from misaka.core.research.tool_policy import research_tools, review_readers

    available = ("read", "bash", "edit", "write", "doc_read", "misaka_research_view", "doc_find", "unknown")
    assert "bash" in research_tools(available)
    assert review_readers(available) == ("read", "doc_read", "misaka_research_view", "doc_find")
    assert review_readers(["doc_read"]) == ("doc_read",)


def test_stale_change_identifies_the_part_and_the_cause():
    from misaka.core.research import adjudication

    issues = adjudication.problems(
        "Title", "Changed", None, [],
        {"sources": [{"status": "located", "path": "sources/item.txt"}]},
        [{"passage": "Removed", "locator": "sources/item.txt", "reason": "Original."}])
    assert issues[0]["code"] == "change_source"
    assert "changes[0].passage" in issues[0]["message"]


def test_repair_keeps_only_explicit_dispositions_with_matching_submission():
    from misaka.core.research import adjudication

    target = {"review_submission_id": 12}
    prior = {"target": target, "markdown": "Before",
             "resolutions": [{"issue": 1, "decision": "reject", "reason": "Source."}],
             "changes": [{"passage": "Before", "locator": "sources/item.txt", "reason": "Corrected."}]}
    patch = {"target": target, "markdown": "After", "retain_resolutions": True}
    assert adjudication.inherit(prior, patch)["resolutions"] == prior["resolutions"]
    assert not adjudication.inherit(prior, patch).get("changes")
    assert not adjudication.inherit(prior, dict(patch, retain_resolutions=False)).get("resolutions")
    other = dict(patch, target={"review_submission_id": 13})
    assert not adjudication.inherit(prior, other).get("resolutions")


def test_resolutions_cannot_add_unreceived_opinions():
    from misaka.core.research import adjudication

    review = {"issues":[{"question":"Check the figure."}]}
    replies = [{"issue":1, "decision":"accept", "reason":"Done.\n\n2. 评审原问题《红队指出，例证错误。》"}]
    assert any(p["code"] == "unbound_attribution"
               for p in adjudication.problems("Base", "Base", review, replies, {}))
    assert "\n2. " not in adjudication.appendix(review, replies)


def test_explicit_empty_list_can_remove_an_unknown_issue(lab, monkeypatch):
    tid, _ = artifacts._reviewed(lab)
    calls = []

    def write(prompt, send):
        calls.append(1)
        replies = [{"issue":99, "decision":"reject", "reason":"Check."}] if len(calls) == 1 else []
        send("test", markdown="Initial article reviewing the evidence.", resolutions=replies, changes=[])
        return None, "done", None

    answer = artifacts._adjudicate(lab, tid, write)
    assert len(calls) == 2
    assert answer["content"].startswith("Initial article")


def test_quoted_error_from_submitted_review_is_not_a_new_statement(lab, monkeypatch):
    tid, _ = artifacts._reviewed(lab)
    receipt = report.review_receipt
    wrong = "5.9% − 6.2% = +0.3 个百分点"
    corrected = "5.9% − 6.2% = -0.3 个百分点"

    def with_issue(*args, **kwargs):
        value = receipt(*args, **kwargs)
        value["issues"] = [{"question": wrong + " 的符号是否有误？", "rationale":"Check sign.", "material": True}]
        return value

    monkeypatch.setattr(report, "review_receipt", with_issue)
    calls = []

    def write(prompt, send):
        calls.append(1)
        send("test", markdown="Initial article reviewing the evidence.",
             resolutions=[{"issue":1, "decision":"accept", "reason":corrected}])
        return None, "done", None

    answer = artifacts._adjudicate(lab, tid, write)
    assert len(calls) == 1 and corrected in answer["content"] and wrong in answer["content"]
    assert "percentage_sign" not in {x["code"] for x in verification.verify(lab.con, lab.run)["issues"]}
    spoof = verification.verify(lab.con, lab.run, answer["content"])
    assert "percentage_sign" in {x["code"] for x in spoof["issues"]}

    # Rechecking an accepted draft must not use the recovery writer.
    def forbidden(*args, **kwargs):
        raise AssertionError("Historical verification invoked draft recovery")

    monkeypatch.setattr(report, "_intact", forbidden)
    assert "review_changed" not in {x["code"] for x in verification.verify(lab.con, lab.run)["issues"]}


def test_repair_tool_reads_exact_base_and_rejects_repeated_wrong_edits(lab, monkeypatch):
    tid, _ = artifacts._reviewed(lab)
    original = "Initial article reviewing the evidence."
    sha = drafts.digest(original + "\n")

    def write(prompt, send):
        from misaka.ai.utils.validation import validateToolArguments
        from misaka.core.research.adjudication import CandidateText

        def validated(**args):
            call = SimpleNamespace(name=drafts.TOOL, arguments=args, argumentsError=None)
            return validateToolArguments(SimpleNamespace(name=drafts.TOOL, parameters=CandidateText), call)

        result = send("show", **validated(read_base_line=1))
        with pytest.raises(ValueError, match="alone"):
            send("mixed", **validated(read_base_line=1, read_version=1))
        for same in (original, original + " "):
            with pytest.raises(ValueError, match="unchanged"):
                send("noop", **validated(base_sha256=sha, edits=[{"before": original, "after": same}]))
        assert original in result["content"][0]["text"]
        assert sha in result["content"][0]["text"]
        assert "terminate" not in result
        with pytest.raises(ValueError, match="read_base_line"):
            send("bad", base_sha256=sha, edits=[{"before":"not here","after":"error"}])
        with pytest.raises(ValueError, match=sha):
            send("bad2", base_sha256="0"*64, edits=[])
        send("complete", base_sha256=sha, edits=[])
        return None, "done", None

    assert artifacts._adjudicate(lab, tid, write)["content"].startswith(original)


def test_no_progress_in_candidate_editing_yields_control(lab):
    tid, _ = artifacts._reviewed(lab)

    def write(prompt, send):
        for i in range(19):
            with pytest.raises(ValueError):
                send(f"stale{i}", base_sha256="0"*64, edits=[])
        result = send("last", base_sha256="0"*64, edits=[])
        assert result["terminate"] and "20" in result["content"][0]["text"]
        raise RuntimeError("coordinator owns recovery")

    with pytest.raises(RuntimeError, match="coordinator owns recovery"):
        artifacts._adjudicate(lab, tid, write)
    assert not runs.artifacts(lab.con, lab.run["id"], kind="final")


@pytest.mark.parametrize("name", ["misaka_research_decide","misaka_research_reconcile","misaka_research_dispose"])
def test_decision_stages_may_not_change_the_evidence(monkeypatch, name):
    from misaka.core.research import planner

    options = []

    def capture(worker, cfg, prompt, **kw):
        options.append(kw)
        return None, "Recorded.", None

    monkeypatch.setattr(planner, "_call", capture)
    planner.commanded(None, {}, "Use the saved record", command=object(), name=name, recorded=lambda: "accepted")
    assert options[0].get("review_only")


def test_draft_rereading_shifted_ranges_prompts_a_section_only_on_overlapping_reads():
    from misaka.core.research.progress import DraftReads

    guard = DraftReads()
    def read(i, start):
        text = "\n".join(f"Verbatim line of a saved synthesis {n}" for n in range(start, start + 80))
        return _draft_turn(i, "bash", {"command": f"sed {start}"}, text)

    for i in range(25):
        assert not guard.observe(read(i, i * 80))
    actions = [guard.observe(read(25 + i, i)) for i in range(6)]
    assert actions == [None] * 5 + ["save"]
    assert not guard.observe(read(30, 5))  # same turn callback
    assert not guard.observe(_draft_turn(31, "misaka_research_report",
                                        {"markdown": "One checked section."}, "Saved", version=2))
    assert not guard.observe(read(32, 0))
    assert not guard.observe(read(33, 3000))
    assert not guard.observe(SimpleNamespace(toolResults=[], toolBatchTerminated=True))


def _draft_turn(i, name, args, text, *, version=None):
    call = {"type": "toolCall", "name": name, "arguments": args, "id": str(i)}
    result = {"toolName": name, "toolCallId": str(i), "content": [{"type": "text", "text": text}]}
    if version is not None:
        result["details"] = {"version": version}
    return SimpleNamespace(message={"requestId": str(i), "content": [call], "stopReason": "toolUse"},
                           toolResults=[result], toolBatchTerminated=False)


def test_draft_pauses_only_on_repeated_receipts_without_new_evidence():
    from misaka.core.research.progress import DraftReads

    guard = DraftReads()
    def turn(i, n):
        return _draft_turn(i, "read", {"path": str(n)}, f"saved evidence at {n}")
    for i in range(30):
        assert guard.observe(turn(i, i)) is None
    actions = [guard.observe(turn(i+30, i%2)) for i in range(20)]
    assert [(i+1,s) for i,s in enumerate(actions) if s] == [(6,"save"),(12,"change"),(20,"pause")]


async def test_draft_steering_is_scoped_and_preserves_turn_hooks(tmp_path):
    from test_research_truncation_continuation import _window

    window, sent = _window(tmp_path, [])
    session = window.session
    handled = []
    async def original(turn, signal):
        handled.append(turn.message["requestId"])
    session.agent.finishTurn = original
    async def send(message, options):
        if message["customType"] != "research-phase":
            assert options.get("deliverAs") == "steer" and not options.get("triggerTurn")
            sent.append(message["content"])
            return
        for i in range(22):
            turn = _draft_turn(i, "read", {"path": str(i%2)}, "same")
            decision = await session.agent.finishTurn(turn, None)
            if decision:
                assert decision.action == "end"
                break

    session.sendCustomMessage = send
    try:
        from misaka.core.research.progress import DraftStalled

        with pytest.raises(DraftStalled, match="20"):
            await window._execute_turn("draft", {"session_dir": str(tmp_path), "drafting": True})
        assert len(handled) == 22
        assert len(sent) == 2 and "misaka_research_report" in sent[0]
        assert session.agent.finishTurn is original
    finally:
        await window.close()


def test_only_complete_document_replays_across_recoveries_can_pause_a_draft():
    from misaka.core.research.progress import DraftReads

    def replay(interruption=None, recoveries=2):
        entries = {"root": {"type": "message"}}
        manager = SimpleNamespace(getEntry=entries.get, getLeafId=lambda: next(reversed(entries)))
        guard = DraftReads(manager)
        for i in range(21):
            if 0 < i <= recoveries:
                entries[i] = {"type": "compaction", "details": {"contextChange": "overflow_recovery"},
                              "parentId": manager.getLeafId()}
            lines = [f"Data row with measured value {k}" for k in range(70)]
            lines = lines[i:] + lines[:i]
            turn = _draft_turn(i, "bash", {"command": f"view {i}"}, "\n".join(lines))
            if i == 10:
                if interruption == "cell":
                    turn.toolResults[0]["content"][0]["text"] += "\n−0.3"
                if interruption == "image":
                    turn.toolResults[0]["content"].append({"type": "image", "data": "row"})
                if interruption == "saved":
                    turn.toolResults += _draft_turn(i + 50, "misaka_research_report", {}, "Saved").toolResults
                if interruption == "user":
                    entries["user"] = {"type": "message", "message": {"role": "user"},
                                       "parentId": manager.getLeafId()}
            result = guard.observe(turn)
        return result

    assert replay() == "pause"
    assert replay(recoveries=1) != "pause"
    for k in ("cell", "image", "saved", "user"):
        assert replay(k) != "pause"


def test_repeated_inspection_does_not_break_a_draft_loop_but_new_editions_do():
    from misaka.core.research.progress import DraftReads

    for name, field in [("read", "path"), ("doc_read", "doc_id"), ("grep", "path"), ("ls", "path")]:
        guard = DraftReads()
        lines = [f"Same line in all the consulted editions {n}" for n in range(50)]
        for i in range(25):
            guard.recoveries += 1
            text = "\n".join(lines[i:] + lines[:i])
            assert guard.observe(_draft_turn(i, name, {field: f"edition{i}"}, text)) != "pause"
        for i in range(1, 21):
            guard.recoveries += 1
            receipt = _draft_turn(i+100, name, {field: "edition24", "offset": i}, "\n".join(lines))
            result = guard.observe(receipt)
            if i < 20:
                assert result != "pause"
            if result in {"change", "save"}:
                guard.observe(_draft_turn(i+200, "misaka_research_report", {}, "No sections", version=0))
        assert result == "pause"


async def test_draft_reminder_is_scoped_to_its_own_report(lab, monkeypatch):
    from misaka.core.research.wiring import research

    monkeypatch.setattr(research, "_con", lambda: lab.con)
    part = research.ResearchPart.__new__(research.ResearchPart)
    phase = {"role": "custom", "customType": "research-phase",
             "details": {"stage": "adjudication_draft", "run_id": "one"}}
    hint = {"role": "custom", "customType": "research-draft-reminder", "details": {"run_id": "one"}}
    other = {**hint, "details": {"run_id": "two"}}
    body = {"role": "assistant", "stopReason": "stop", "content": [{"type": "text", "text": "old"}]}
    final = {"role": "custom", "customType": "research-final",
             "details": {"run_id": "one", "final_artifact": "sealed"}}
    messages = [phase, hint, body, final, other]
    kept = (await part.context({"messages": messages}, None))["messages"]
    assert hint not in kept and body not in kept and final in kept and other in kept
    assert messages == [phase, hint, body, final, other]


def test_workspace_notes_keep_reader_text_and_reopen(lab, monkeypatch):
    plain(lab, monkeypatch)
    monkeypatch.setattr(report, "_workspace_edition", lambda con, rid: True)
    monkeypatch.setattr(modes, "review_risks", lambda *_: ["ocr"])
    final = artifacts._adjudicate(lab, None, lambda *_: pytest.fail("A note must not spawn a writer"))
    meta = json.loads(runs.artifact(lab.con, final["artifact"])["metadata_json"])
    assert final["content"] == "One answer.\n"
    assert meta["quality"] == "limited" and meta["separate_notes"] and meta["limitations"]
    assert artifacts._adjudicate(lab, None, None)["artifact"] == final["artifact"]


def test_workspace_evidence_gap_does_not_replace_body(lab, monkeypatch):
    plain(lab, monkeypatch)
    monkeypatch.setattr(report, "_workspace_edition", lambda con, rid: True)
    monkeypatch.setattr(verification, "verify", lambda *_: {
        "issues": [{"code":"quote_mismatch", "message":"A source is inconclusive.",
                    "scope":"upstream", "severity":"error"}],
        "risks": [], "sources": [], "calculations": [], "corrections": [], "quality":"limited"})
    final = artifacts._adjudicate(lab, None, lambda *_: pytest.fail("Evidence gap is not a rewrite"))
    assert final["content"] == "One answer.\n" and final["quality"] == "limited"


def test_correction_adapts_to_reader_without_literal_reproduction():
    claim = "旧馆在开学后才首次开门"
    correction = "女工女工早已有夜读活动。"
    assert not report._repeats_withdrawn_statement(claim, correction, "女工早已有夜读活动。")
    assert not report._repeats_withdrawn_statement(claim, correction, "“旧馆在开学后才首次开门”这句话已被反证。")
    assert report._repeats_withdrawn_statement(claim, correction, claim + "。")


def test_seal_replayed_full_manuscript_keeps_prior_contents():
    from misaka.core.research.drafts import _full_manuscript
    saved = "# 问题\n" + "".join(f"第{i}节：原文摘录与说明，区分起因和证据支持度。\n" for i in range(28))
    assert _full_manuscript(saved, saved + "结论。")
    assert _full_manuscript(saved, saved)
    assert not _full_manuscript(saved, "接续上一段。")
    with pytest.raises(ValueError, match="replace=true"):
        _full_manuscript(saved, saved.replace("第18节", "第十八节"))


def test_author_correction_survives_parameter_normalization():
    from misaka.ai.utils.validation import validateToolArguments
    from misaka.core.research.adjudication import CandidateText, amend
    name = "misaka_research_report"
    base = "第一行。\n第二行。"
    fields = {"base_sha256": drafts.digest(base), "edits": [{"line": 1, "after":"改后的行。"}]}
    params = validateToolArguments(
        SimpleNamespace(name=name, parameters=CandidateText),
        SimpleNamespace(name=name, arguments=fields, argumentsError=None),
    )
    assert "before" not in params["edits"][0]
    assert amend(base, CandidateText.model_validate(params)) == "改后的行。\n第二行。"
    with pytest.raises(ValueError, match="Omit before"):
        CandidateText.model_validate({"edits":[{"line":1, "after":"改后", "before":None}]})
