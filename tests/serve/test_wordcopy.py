"""Read exported copies through the document reader and inspect their Word parts."""

from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest
from docx import Document

from misaka.core.documents.office import docx as reader
from misaka.serve.wordcopy import render_docx

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


@pytest.mark.parametrize(
    "version,edition,rate,other,conclusion",
    [
        (1, "甲版", "90%", "80%", "仅限在册户。"),
        (2, "乙版", "80%", "90%", "仅限在册户。"),
        (3, "乙版", "80%", "90%", "作者手改，不能推及全县。"),
    ],
)
def test_copy_preserves_the_selected_text_table_and_source_version(
    tmp_path, version, edition, rate, other, conclusion
):
    title = "安平县赈务摘录 & 𠮷"
    body = (
        f"## 领取情况\n\n在册领取比例为 {rate}。[1:2][1:3]\n"
        "| 项目 | 数值 |\n| :--- | ---: |\n"
        f"| 在册户数 | 100 |\n| 领取比例 | {rate} |\n\n{conclusion}"
    )
    sources = [
        {"label": "领粮簿", "page": 2, "quote": "在册一百户。", "version": edition},
        {"label": "领粮簿", "page": 3, "quote": f"领取 {rate}。", "version": edition},
    ]
    payload = render_docx(
        title=title, body=body, sources=sources, adopted=True, pending=[], version=version
    )
    path = tmp_path / "副本.docx"
    path.write_bytes(payload)
    assert reader.title(path) == title
    text = reader.render(path)
    assert "## 领取情况" in text
    assert f"在册领取比例为 {rate}。[1:2][1:3]" in text
    assert conclusion in text and other not in text
    assert f"第 {version} 版" in text and "作者已采用" in text and "草稿" not in text
    assert "领粮簿" in text and edition in text and f"领取 {rate}。" in text
    assert "第 2 页" in text and "第 3 页" in text
    table, = Document(BytesIO(payload)).tables
    assert [[cell.text for cell in row.cells] for row in table.rows] == [
        ["项目", "数值"], ["在册户数", "100"], ["领取比例", rate]
    ]


def test_draft_lists_the_open_checks_without_treating_a_citation_as_a_footnote():
    pending = ["待补原文", "复核样本口径"]
    sources = [{"index": 2, "label": "附注", "page": 5, "quote": "流民不入册。", "version": "乙"}]
    payload = render_docx(
        title="核查", body="范围有限。[2:5]", sources=sources,
        adopted=False, pending=pending, version=7,
    )
    text = "\n".join(p.text for p in Document(BytesIO(payload)).paragraphs)
    assert "草稿" in text and "作者尚未采用" in text and "待核" in text
    assert "范围有限。[2:5]" in text
    assert any("[2:5]" in line and "第 5 页" in line for line in text.splitlines())
    assert pending == ["待补原文", "复核样本口径"]
    assert all(item in text for item in pending)
    assert text.index("2 项待核") < text.index("范围有限。") < text.index("待核事项（2）")
    assert text.endswith(pending[-1])
    with ZipFile(BytesIO(payload)) as archive:
        assert "word/footnotes.xml" not in archive.namelist()


def test_native_notes_in_paragraphs_and_tables_survive_readback(tmp_path):
    payload = render_docx(
        title="题记", adopted=False, pending=[], sources=[], version=4,
        body=(
            "引文[^甲]与补记[^2]。\n\n"
            "地名 | 说明\n--- | ---\n安平 | 旧称\\|新称[^甲]\n\n"
            "[^2]: 补记 & <校勘>。\n[^甲]: 据卷首说明 [1:5]。"
        ),
    )
    path = tmp_path / "脚注.docx"
    path.write_bytes(payload)
    text = reader.render(path)
    assert "## Footnotes" in text
    assert "据卷首说明 [1:5]。" in text and "补记 & <校勘>。" in text
    assert Document(path).tables[0].cell(1, 1).text == "旧称|新称"
    with ZipFile(path) as archive:
        doc = ET.fromstring(archive.read("word/document.xml"))
        notes = ET.fromstring(archive.read("word/footnotes.xml"))
        refs = [ref.get(W + "id") for ref in doc.iter(W + "footnoteReference")]
        ids = [note.get(W + "id") for note in notes if note.find(".//" + W + "footnoteRef") is not None]
        assert len(set(refs)) == 3 and refs == ids
        rels = ET.fromstring(archive.read("word/_rels/document.xml.rels"))
        assert any(r.get("Type").endswith("/footnotes") and r.get("Target") == "footnotes.xml" for r in rels)
        types = ET.fromstring(archive.read("[Content_Types].xml"))
        assert any(t.get("PartName") == "/word/footnotes.xml" for t in types)


def test_unmatched_author_text_is_not_discarded():
    body = "甲 | 乙\n缺注[^未定]。\n[^草稿]: 尚未引用的注释。"
    payload = render_docx(
        title="草稿标题", body=body, sources=[], adopted=False, pending=[], version=1
    )
    document = Document(BytesIO(payload))
    assert not document.tables
    assert all(line in [p.text for p in document.paragraphs] for line in body.splitlines())


def test_pending_check_remains_marked_even_if_author_adopted_the_version():
    snapshot = {
        "title": "核查摘录", "body": "范围待定。", "sources": [], "adopted": True,
        "pending": ["待核原页"], "version": 2,
    }
    payload = render_docx(**snapshot)
    assert render_docx(**snapshot) == payload
    text = "\n".join(p.text for p in Document(BytesIO(payload)).paragraphs)
    assert "草稿" not in text and "作者已采用" in text and "待核原页" in text
