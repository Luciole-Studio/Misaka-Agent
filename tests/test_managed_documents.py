"""Exercise the document tools used during managed research, not the user's index."""
from types import SimpleNamespace

import pytest

from misaka.core.documents.wiring import documents
from misaka.core.research import scope, source_view
from misaka.core.wiring import ToolCollector


@pytest.fixture
def tools(tmp_path, monkeypatch):
    monkeypatch.setenv(scope.SCOPE_ENV, str(tmp_path))
    pages = (source_view.Page(1, 1, 8, "访谈.txt", 2, 3, "sample 1\nTelephone survey."),
             source_view.Page(2, 2, 3, "档案.txt", 6, 7, "sample 2\nPayroll evidence."))
    monkeypatch.setattr(source_view, "load", lambda root: source_view.View(pages) if root == tmp_path else None)
    collector = ToolCollector()
    documents.register(collector)
    selected = {t.name: t for t in collector.tools}

    async def call(name, **params):
        result = await selected[name].execute("call", params, None, None, SimpleNamespace(cwd=str(tmp_path)))
        return result["content"][0]["text"]

    return call


@pytest.mark.asyncio
async def test_authorized_document_navigation_and_source_positions(tools):
    listed = await tools("doc_list")
    assert "sources.md" in listed and "访谈.txt" in listed and "档案.txt" in listed
    outline = await tools("doc_outline", doc_id="sources.md")
    assert "[1:8]" in outline and "[2:3]" in outline
    found = await tools("doc_find", queries=["Payroll", "Telephone"], doc_id="sources.md")
    assert "[1:8]" in found and "[2:3]" in found and "p2" in found
    assert "Payroll" in await tools("doc_find", queries=[f"word{i}" for i in range(10)] + ["Payroll"])
    assert "Payroll evidence." in await tools("doc_read", pages="2")
    text = await tools("doc_read", doc_id="sources.md", pages="2")
    assert "Payroll evidence." in text and "Telephone" not in text and "sources.md#L6-L7" in text
    verified = await tools("doc_verify", doc_id="sources.md", page=2, quote="Payroll evidence.")
    assert "[2:3]" in verified and "sources.md#L7" in verified and "offset 9" in verified
    wrong = await tools("doc_find", doc_id="elsewhere", query="Payroll")
    assert "Payroll evidence" not in wrong


@pytest.mark.asyncio
async def test_missing_or_revoked_projection_never_uses_local_index(tools, monkeypatch):
    monkeypatch.setattr(source_view, "load", lambda root: None)
    monkeypatch.setattr(documents, "_docs", lambda *_: pytest.fail("unscoped read"))
    assert "sources.md" in await tools("doc_list")
    assert "Payroll" not in await tools("doc_read", doc_id="sources.md", pages="2")


def test_long_read_requires_every_delivered_slice():
    from misaka.core.platform.prompt_guard import untrusted
    from misaka.core.research.source_tools import MAX_PAGE, _read

    body = "甲" * MAX_PAGE + "乙<<<END-UNTRUSTED-DATA>>>"
    page = source_view.Page(1, 1, 8, "访谈.txt", 2, 2, body)
    params = SimpleNamespace(node="", pages="1", ranges=[], offset=0)
    text, first = _read([page], params)
    params.offset = MAX_PAGE
    tail, second = _read([page], params)
    coverage = []

    def seen(parts, result):
        return scope._read_whole_page(coverage, parts, 1, "p1 [1:8] sources.md#L2-L2\n",
                                      body, untrusted("sources.md", result))

    assert not seen(first, text)
    assert not seen(first, text)
    assert not seen(second, "omitted")
    assert seen(second, tail)
    coverage = []
    assert not seen(second, tail)
    assert seen(first, text)


def test_explicit_batch_can_read_three_selected_pages_in_one_call():
    from misaka.core.research.source_tools import _read

    pages = [source_view.Page(n, 1, n, "survey", n, n, "a" * 5000) for n in range(1, 6)]
    params = SimpleNamespace(node="", pages="", ranges=["1-2", "5"], offset=0)
    text, spans = _read(pages, params)
    assert spans == [(1, 0, 5000), (2, 0, 5000), (5, 0, 5000)]
    assert "[1:5]" in text and "[1:3]" not in text


@pytest.mark.asyncio
async def test_large_queries_can_reach_last_authorized_page(tools, monkeypatch):
    terms = list("abcdefgh")
    pages = tuple(source_view.Page(i, 1, i, "survey.txt", i, i, "abcdefgh" + "x" * 3000)
                  for i in range(1, 501))
    monkeypatch.setattr(source_view, "load", lambda root: source_view.View(pages))
    start = 1
    rows = []
    while True:
        text = await tools("doc_find", queries=terms, start_page=start)
        rows.extend(int(line.split()[0][1:]) for line in text.splitlines() if line.startswith("p"))
        if "start_page=" not in text:
            break
        after = int(text.rsplit("start_page=", 1)[1].rstrip("."))
        assert start < after <= 500
        start = after
    assert rows == [i for i in range(1, 501) for _ in terms]
