"""The card records the exact selected excerpt without a second model round."""

import json

import pytest
import test_research_long_artifacts as artifacts

from misaka.core.research import verification

lab = artifacts.lab


@pytest.mark.parametrize("extra", [{"doc_id": "sources.md", "page": 2}, {"page": 2}])
async def test_card_note_accepts_file_page_alongside_precise_line(lab, extra):
    task = await artifacts._card(lab)
    part, *_ = artifacts._claim(lab, lab.con, task, "quote")
    tool = artifacts._tool(part.tools, "misaka_card_note")
    (lab.tmp / "sources.md").write_text("[1:1]\n甲\n\n[2:1]\n旧馆记录", encoding="utf8")
    item = {"source_file": "sources.md#L5-L5", "text": "见原件", "quote": "旧馆记录", **extra}
    await tool.execute("n", {"text": "查证", "findings": [item]}, None, None, None)
    event, = lab.con.execute("SELECT payload FROM events WHERE kind='card_evidence' AND task_id=?", (task,))
    saved, = json.loads(event[0])["findings"]
    assert saved["source_file"] == "sources.md#L5-L5"
    assert not {"doc_id", "page", "printed_page"}.intersection(saved)


async def test_note_records_and_returns_inferred_lines(lab):
    task = await artifacts._card(lab)
    part, *_ = artifacts._claim(lab, lab.con, task, "quote")
    tool = artifacts._tool(part.tools, "misaka_card_note")
    (lab.tmp / "sources.md").write_bytes("[1:1]\r\n旧校\r\n\r\n[2:1]\r\n交由董事续办".encode("utf-8-sig"))
    finding = {"text": "系接办", "source_file": "sources.md", "quote": "董事续办"}
    result = await tool.execute("n", {"text": "working", "findings": [finding]}, None, None, None)
    assert "sources.md#L5-L5" in result["content"][0]["text"]
    event, = lab.con.execute("SELECT payload FROM events WHERE kind='card_evidence' AND task_id=?", (task,))
    saved, = json.loads(event[0])["findings"]
    assert saved["source_file"] == "sources.md#L5-L5"
    assert saved["quote"] == finding["quote"]


@pytest.mark.parametrize(("source", "quote"), [
    ("旧校\n旧校", "旧校"), ("aaa", "aa"), ("旧校", "校舍"),
    ("-12.3%", "12.3%"), ("12.3%", "12.3"), ("12.3%", "2.3%"),
])
def test_ambiguous_or_partial_excerpts_need_review(tmp_path, source, quote):
    (tmp_path / "sources.md").write_text("正文\n" + source, encoding="utf8")
    items = [{"source_file": "sources.md", "quote": text} for text in ("正文", quote)]
    with pytest.raises(ValueError, match=r"findings\[1\]"):
        verification.check_note(str(tmp_path), items, None)
    assert [item["source_file"] for item in items] == ["sources.md"] * 2


def test_excerpt_never_searches_outside_scope(tmp_path):
    path = tmp_path / "sources.md"
    path.write_text("旧校\n旧校\n校舍", encoding="utf8")
    note = {"source_file": "sources.md", "quote": "校舍"}
    with pytest.raises(ValueError, match="unavailable"):
        verification.check_note(str(tmp_path), [note], frozenset({tmp_path / "other.txt"}))
    assert note["source_file"] == "sources.md"
    allowed = frozenset({path.resolve()})
    explicit = {"source_file": "sources.md#L2", "quote": "旧校"}
    verification.check_note(str(tmp_path), [note, explicit], allowed)
    assert note["source_file"] == "sources.md#L3-L3"
    assert explicit["source_file"] == "sources.md#L2"


async def test_managed_note_keeps_located_and_unresolved_quotations(lab):
    task = await artifacts._card(lab)
    part, *_ = artifacts._claim(lab, lab.con, task, "quote")
    lab.monkeypatch.setenv("MISAKA_MANAGED_RESEARCH", str(lab.tmp))
    tool = artifacts._tool(part.tools, "misaka_card_note")
    (lab.tmp / "sources.md").write_text("[1:1]\n旧校\n旧校\n交接清册", encoding="utf8")
    records = [{"source_file": "sources.md", "text": quote, "quote": quote} for quote in ("旧校", "交接清册")]
    result = await tool.execute("n", {"text": "查证", "findings": records}, None, None, None)
    assert "sources.md#L4-L4" in result["content"][0]["text"]
    event, = lab.con.execute("SELECT payload FROM events WHERE kind='card_evidence' AND task_id=?", (task,))
    receipt = json.loads(event[0])
    assert len(receipt["findings"]) == 1
    assert "旧校" in receipt["uncertain"][0] and "未核实" in receipt["uncertain"][0]


def test_consecutive_capped_card_calls_do_not_loop():
    from misaka.core.research.owner import CardCutRecovery

    guard = CardCutRecovery()
    actions = frozenset({"misaka_card_complete"})
    hint, stop = guard(actions)
    assert not stop and "more=true" in hint and "base_version" in hint
    assert guard(actions)[1]


def test_project_only_older_recoverable_unsigned_read_receipts():
    from misaka.ai.types import ToolResultMessage
    from misaka.core.platform.prompt_guard import untrusted
    from misaka.core.research.navigation import project_reads

    def receipt(n):
        text = f"p{n} [1:{n}] sources.md#L10-L13\n但是，但是，但是，然而" + "long " * 1850 + "更正，数字已作废。"
        return {"role": "toolResult", "toolCallId": str(n), "toolName": "doc_read", "isError": False, "timestamp": 1,
                    "details": {"study_spans":[[n, 27, 9330]]},
                    "content": [{"type": "text", "text": untrusted("sources.md", text)}]}

    signed = receipt(2)
    signed["content"][0]["textSignature"] = "opaque"
    messages = [receipt(1), signed, ToolResultMessage.model_validate(receipt(3)), *map(receipt, range(4, 9))]
    result = project_reads(messages)
    assert result[-2:] == messages[-2:] and result[1] is signed
    assert len(messages[0]["content"][0]["text"]) > 9000
    short = result[0]["content"][0]["text"]
    assert all(word in short for word in ("[1:1]", "doc_read", "start=27", "更正，数字已作废"))
    assert result[2].toolCallId == "3" and result[2].details == messages[2].details
    assert len(short) < 1000 and len(result[2].content[0].text) < 1000


async def test_synthesis_keeps_recent_pages_corrections_and_all_recall_locations(tmp_path):
    from misaka.core.platform.prompt_guard import untrusted
    from misaka.core.research.scope import ResearchScope

    msgs = []
    for page in range(1, 31):
        body = f"p{page} [1:{page}] sources.md#L3-L4\n" + "ordinary shared text " * 110 + "勘误：原表第四列作废"
        msgs.append({"role": "toolResult", "toolCallId": str(page), "toolName": "doc_read",
                         "details": {"study_spans": [[page, 8, len(body)]]},
                         "content": [{"type": "text", "text": untrusted("sources.md", body)}]})
    before = json.dumps(msgs)
    result = await ResearchScope(tmp_path).context({"messages":msgs}, None)
    assert result and json.dumps(msgs) == before
    projected = result["messages"]
    assert projected[-2:] == msgs[-2:] and len(projected) == len(msgs)
    assert [m["toolCallId"] for m in projected] == [m["toolCallId"] for m in msgs]
    for n, row in enumerate(projected, 1):
        text = row["content"][0]["text"]
        assert "原表第四列作废" in text and f"[1:{n}]" in text
    assert "start=8" in projected[0]["content"][0]["text"]
    assert len(projected[0]["content"][0]["text"]) < 800
