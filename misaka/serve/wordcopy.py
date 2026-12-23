"""Render an already authorized manuscript snapshot as an editable Word copy."""

import re
from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile, ZipInfo

from docx import Document
from docx.opc.constants import CONTENT_TYPE as CT
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.opc.packuri import PackURI
from docx.opc.part import XmlPart
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt
from docx.text.paragraph import Paragraph

_NOTE = re.compile(r"\[\^([^\]\s]+)\]")
_DEFINITION = re.compile(r" {0,3}\[\^([^\]\s]+)\]:\s*(.+)")
_HEADING = re.compile(r" {0,3}(#{1,6})\s+(.+)")
_INVALID_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_RELATION = {"support": "支持", "contradict": "反证", "indirect": "转引",
             "same_source": "同源", "pending": "待核"}


def _clean(text):
    return _INVALID_XML.sub("\ufffd", text)


def _extract_notes(lines):
    """Leave unused, ambiguous or incomplete definitions in the author's text."""
    definitions, referenced = {}, set()
    for i, line in enumerate(lines):
        if match := _DEFINITION.fullmatch(line):
            name, text = match.groups()
            definitions[name] = (i, text) if name not in definitions else None
        else:
            referenced.update(_NOTE.findall(line))
    notes = {}
    for name, definition in definitions.items():
        if definition and name in referenced:
            i, text = definition
            notes[name] = text
            lines[i] = ""
    return notes


def _add_footnotes(document, texts):
    """Word requires a separate part, two separator notes and one ID per reference."""
    root = OxmlElement("w:footnotes")

    def new_note(i, kind=None):
        note = OxmlElement("w:footnote")
        note.set(qn("w:id"), str(i))
        if kind:
            note.set(qn("w:type"), kind)
        paragraph = Paragraph(OxmlElement("w:p"), document)
        note.append(paragraph._p)
        root.append(note)
        return paragraph

    for i, kind in ((-1, "separator"), (0, "continuationSeparator")):
        new_note(i, kind).add_run()._r.append(OxmlElement(f"w:{kind}"))
    for i, text in enumerate(texts, 1):
        paragraph = new_note(i)
        mark = paragraph.add_run()
        mark.font.superscript = True
        mark._r.append(OxmlElement("w:footnoteRef"))
        paragraph.add_run(" " + text).font.size = Pt(10)
    part = XmlPart(PackURI("/word/footnotes.xml"), CT.WML_FOOTNOTES, root, document.part.package)
    document.part.relate_to(part, RT.FOOTNOTES)


def _cells(line):
    cells = re.split(r"(?<!\\)\|", line.strip().removeprefix("|"))
    if not cells[-1]:
        cells.pop()
    return [cell.strip().replace(r"\|", "|") for cell in cells]


def _table_rows(lines, start):
    if start + 1 >= len(lines) or "|" not in lines[start] or "|" not in lines[start + 1]:
        return []
    header, divider = _cells(lines[start]), _cells(lines[start + 1])
    if not 1 <= len(header) == len(divider) <= 63:
        return []
    if not all(re.fullmatch(r":?-+:?", cell) for cell in divider):
        return []
    rows = [header]
    i = start + 2
    while i < len(lines) and "|" in lines[i]:
        cells = _cells(lines[i])
        if len(cells) != len(header):
            break
        rows.append(cells)
        i += 1
    return rows


def _blocks(lines):
    """Share Markdown interpretation with the serialized copy check."""
    i = 0
    while i < len(lines):
        if rows := _table_rows(lines, i):
            yield "table", rows
            i += len(rows) + 1  # the Markdown divider
            continue
        if heading := _HEADING.fullmatch(lines[i]):
            yield len(heading[1]), heading[2]
        elif lines[i].strip():
            yield 0, lines[i]
        i += 1


def _write_body(document, body):
    lines = body.splitlines()
    definitions = _extract_notes(lines)
    notes = []

    def write_text(paragraph, text):
        start = 0
        for match in _NOTE.finditer(text):
            if match[1] not in definitions:
                continue
            paragraph.add_run(text[start:match.start()])
            notes.append(definitions[match[1]])
            ref = OxmlElement("w:footnoteReference")
            ref.set(qn("w:id"), str(len(notes)))
            mark = paragraph.add_run()
            mark.font.superscript = True
            mark._r.append(ref)
            start = match.end()
        paragraph.add_run(text[start:])

    for level, rows in _blocks(lines):
        if level == "table":
            table = document.add_table(rows=0, cols=len(rows[0]), style="Light Shading Accent 1")
            for row in rows:
                for cell, text in zip(table.add_row().cells, row):
                    write_text(cell.paragraphs[0], text)
            table.rows[0]._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
        else:
            write_text(document.add_heading(level=level) if level else document.add_paragraph(), rows)
    if notes:
        _add_footnotes(document, notes)


def _status(version, adopted, pending):
    adoption = "作者已采用" if adopted else "作者尚未采用"
    draft = "" if adopted else "草稿 · "
    summary = f" · {len(pending)} 项待核，详见文末" if pending else ""
    return f"{draft}第 {version} 版 · {adoption}{summary}"


def _source_lines(source):
    page = source["page"]
    label = f"[{source.get('index', 1)}:{page}] {source['label']}（{source['version']}） · 第 {page} 页"
    if source.get("printedPage"):
        label += f" · 纸面页 {source['printedPage']}"
    if "start" in source:
        label += f" · 第 {source['start'] + 1}–{source['end']} 字"
    if "paragraphNumber" in source:
        label += f" · 正文第 {source['paragraphNumber']} 段"
    detail = source["quote"]
    if "relation" in source:
        state = _RELATION.get(source["relation"], "待核")
        who = source.get("checkedBy", "尚未核实")
        detail += f"\n{state} · {who}　{source['reason']}"
    return _clean(label), _clean(detail)


def _decisions(issues, review):
    if review:
        yield _clean("作者核对说明　" + review)
    for issue in issues:
        who = f"{issue['checkedBy']} · " if issue.get("checkedBy") else ""
        yield _clean(f"{who}{issue['decision']} · {issue['question']}\n{issue['reason']}")


def render_docx(
    *, title: str, body: str, sources: list[dict], adopted: bool, pending: list[str], version: int,
    issues=(), review="",
) -> bytes:
    """Render only the selected text and sources, without writing or changing their state."""
    document = Document()
    document.core_properties.title = _clean(title)[:255]
    document.core_properties.author = ""
    document.core_properties.comments = ""
    normal = document.styles["Normal"]
    normal.font.name = "Cambria"
    normal._element.rPr.rFonts.set(qn("w:eastAsia"), "宋体")
    normal.paragraph_format.line_spacing = 1.3

    document.add_heading(_clean(title), level=0)
    document.add_paragraph(_status(version, adopted, pending), style="Subtitle")
    _write_body(document, _clean(body))
    if issues or review:
        document.add_heading("核对与取舍", level=1)
        for decision in _decisions(issues, review):
            document.add_paragraph(decision)
    if sources:
        document.add_heading("参考资料", level=1)
        for source in sources:
            label, detail = _source_lines(source)
            paragraph = document.add_paragraph()
            paragraph.add_run(label).bold = True
            paragraph.add_run("\n" + detail)

    if pending:
        document.add_heading(f"待核事项（{len(pending)}）", level=1)
        for item in pending:
            document.add_paragraph(_clean(item), style="List Bullet")
    # Keep reproducible ZIP timestamps so repeated exports of one version have the same digest.
    package, output = BytesIO(), BytesIO()
    document.save(package)
    with ZipFile(package) as src, ZipFile(output, "w") as dst:
        for name in src.namelist():
            dst.writestr(ZipInfo(name), src.read(name), compress_type=ZIP_DEFLATED)
    return output.getvalue()


def _visible(node):
    text = []
    for item in node.iter():
        if item.tag == qn("w:t"):
            text.append(item.text or "")
        elif item.tag == qn("w:br"):
            text.append("\n")
        elif item.tag == qn("w:tab"):
            text.append("\t")
    return "".join(text)


def verify_docx(content, *, title, body, sources, adopted, pending, version, issues=(), review=""):
    """Compare actual Word parts with this version, including cells and native notes."""
    expected = [_clean(title), _status(version, adopted, pending)]
    lines = _clean(body).splitlines()
    definitions = _extract_notes(lines)
    notes, tables = [], []

    def reference(match):
        if match[1] not in definitions:
            return match[0]
        notes.append(" " + definitions[match[1]])
        return ""

    for kind, data in _blocks(lines):
        if kind == "table":
            tables.append((len(data), len(data[0])))
            expected.extend(_NOTE.sub(reference, cell) for row in data for cell in row)
        else:
            expected.append(_NOTE.sub(reference, data))
    if issues or review:
        expected += ["核对与取舍", *_decisions(issues, review)]
    if sources:
        expected += ["参考资料", *("\n".join(_source_lines(ref)) for ref in sources)]
    if pending:
        expected += [f"待核事项（{len(pending)}）", *map(_clean, pending)]

    try:
        with ZipFile(BytesIO(content)) as archive:
            doc = ET.fromstring(archive.read("word/document.xml"))
            saved = [_visible(p) for p in doc.iter(qn("w:p"))]
            shapes = [(len(t.findall(qn("w:tr"))), len(t.find(qn("w:tr")).findall(qn("w:tc"))))
                      for t in doc.iter(qn("w:tbl"))]
            ids = [r.get(qn("w:id")) for r in doc.iter(qn("w:footnoteReference"))]
            native = {}
            if "word/footnotes.xml" in archive.namelist():
                part = ET.fromstring(archive.read("word/footnotes.xml"))
                native = {n.get(qn("w:id")): _visible(n) for n in part if not n.get(qn("w:type"))}
            if (saved == [s.replace("\r", "\n") for s in expected] and shapes == tables
                    and len(native) == len(ids) == len(set(ids)) and [native[i] for i in ids] == notes):
                return
    except (BadZipFile, ET.ParseError, KeyError, AttributeError) as error:
        raise ValueError("无法回读 Word 副本。") from error
    raise ValueError("Word 副本与所选稿件的正文、表格、脚注或核对记录不一致。")
