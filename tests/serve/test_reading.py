"""The desktop's grants and document reader, using only the suite's temporary home."""

from hashlib import sha256
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image
from PyPDF2 import PdfWriter
from PyPDF2.generic import (
    ArrayObject,
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
    NumberObject,
    TextStringObject,
)
from starlette.exceptions import HTTPException
from starlette.testclient import TestClient

API = "/api/v1"
WORKSPACES = API + "/workspaces"


@pytest.fixture
def client(tmp_path):
    from misaka.serve.app import ServeConfig, create_app

    app = create_app(ServeConfig(port=8765, root=tmp_path / "服务 数据"))
    with TestClient(app, base_url=app.state.origin, headers={"Origin": app.state.origin}) as c:
        code = app.state.auth.issue_code(desktop=True)
        token = c.post("/api/pair", json={"code": code}).json()["token"]
        c.headers["Authorization"] = "Bearer " + token
        yield c


def create(client, name="文献比对"):
    response = client.post(WORKSPACES, json={"name": name})
    assert response.is_success, response.text
    return response.json()["id"]


def pick(client, path):
    manager = client.app.state.auth.issue_manager()
    return client.post(
        WORKSPACES + "/pick", headers={"Authorization": "Bearer " + manager}, json={"directory": str(path)}
    )


def preview(client, path):
    selected = pick(client, path)
    assert selected.is_success, selected.text
    return client.post(WORKSPACES + "/preview", json={"directory": selected.json()["code"]})


def test_unknown_directory_id_is_not_an_implicit_grant(tmp_path):
    from misaka.serve.workspaces import workspace_path

    with pytest.raises(HTTPException) as missing:
        workspace_path(tmp_path, "../other")
    assert missing.value.status_code == 404


def test_new_project_initialized_without_git(client):
    from misaka.serve.workspaces import workspace_path

    wid = create(client)
    project = workspace_path(client.app.state.root, wid)
    assert (project / "PROJECT.md").is_file() and (project / "cards").is_dir()
    assert (project / ".gitignore").is_file() and not (project / ".git").exists()
    assert client.post(WORKSPACES, json={"name": " 文献比对 "}).status_code == 409
    workspaces = client.get(WORKSPACES).json()["workspaces"]
    assert len(workspaces) == 1 and workspaces[0]["id"] == wid
    assert workspaces[0]["name"] == "文献比对" and workspaces[0]["createdAt"]
    assert str(project) not in str(workspaces)


def test_existing_directory_requires_manager_selection_and_confirmation(client, tmp_path):
    from misaka.serve.workspaces import workspace_path

    folder = tmp_path / "甲县 地方志"
    folder.mkdir()
    brief = folder / "PROJECT.md"
    brief.write_text("keep this", encoding="utf-8")
    raw = {"directory": str(folder)}
    assert client.post(WORKSPACES + "/pick", json=raw).status_code == 403
    assert client.post(WORKSPACES + "/preview", json=raw).status_code == 403
    assert client.post(WORKSPACES, json={**raw, "name": "bypass"}).status_code == 400
    plan = preview(client, folder).json()
    assert plan["name"] == folder.name and plan["path"] == str(folder)
    assert ".gitignore" in plan["writes"] and "PROJECT.md" not in plan["writes"]
    assert list(folder.iterdir()) == [brief]
    request = {"name": plan["name"], "grant": plan["grant"]}
    created = client.post(WORKSPACES, json=request)
    assert created.is_success, created.text
    assert workspace_path(client.app.state.root, created.json()["id"]) == folder
    assert brief.read_text(encoding="utf-8") == "keep this"
    assert client.post(WORKSPACES, json=request).status_code == 403


def test_reject_outside_grant(client, tmp_path):
    folder = tmp_path / "授权目录"
    folder.mkdir()
    plan = preview(client, folder).json()
    folder.rename(tmp_path / "old")
    other = tmp_path / "私密"
    other.mkdir()
    folder.symlink_to(other, target_is_directory=True)
    response = client.post(WORKSPACES, json={"name": plan["name"], "grant": plan["grant"]})
    assert response.status_code == 403
    assert not list(other.iterdir())


def test_root_and_home_are_not_projects(client, tmp_path):
    for path in [Path(tmp_path.anchor), Path.home(), client.app.state.root]:
        assert pick(client, path).status_code == 403


def pdf(county, pages=17):
    """Chinese CID text with an explicit Unicode mapping, no machine fonts required."""
    writer = PdfWriter()
    name = NameObject
    descendant = DictionaryObject(
        {
            name("/Type"): name("/Font"),
            name("/Subtype"): name("/CIDFontType0"),
            name("/BaseFont"): name("/STSong-Light"),
            name("/CIDSystemInfo"): DictionaryObject(
                {
                    name("/Registry"): TextStringObject("Adobe"),
                    name("/Ordering"): TextStringObject("GB1"),
                    name("/Supplement"): NumberObject(4),
                }
            ),
        }
    )
    texts = [f"{county}水灾记载第{i}条，河水暴涨，县城东南各庄均有损失。" for i in range(1, pages + 1)]
    glyphs = sorted(set("".join(texts)))
    mapping = "\n".join(f"<{ord(c):04x}> <{ord(c):04x}>" for c in glyphs)
    cmap = DecodedStreamObject()
    cmap.set_data(
        (
            "/CIDInit /ProcSet findresource begin 12 dict begin begincmap\n"
            "1 begincodespacerange <0000> <FFFF> endcodespacerange\n"
            f"{len(glyphs)} beginbfchar\n{mapping}\nendbfchar\n"
            "endcmap CMapName currentdict /CMap defineresource pop end end"
        ).encode()
    )
    font = writer._add_object(
        DictionaryObject(
            {
                name("/Type"): name("/Font"),
                name("/Subtype"): name("/Type0"),
                name("/BaseFont"): name("/STSong-Light"),
                name("/Encoding"): name("/UniGB-UCS2-H"),
                name("/DescendantFonts"): ArrayObject([writer._add_object(descendant)]),
                name("/ToUnicode"): writer._add_object(cmap),
            }
        )
    )
    for text in texts:
        writer.add_blank_page(width=420, height=595)
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 10 Tf 20 520 Td <{text.encode('utf-16-be').hex()}> Tj ET".encode())
        page = writer.pages[-1]
        page[name("/Contents")] = writer._add_object(stream)
        page[name("/Resources")] = DictionaryObject({name("/Font"): DictionaryObject({name("/F1"): font})})
    labels = DictionaryObject({name("/S"): name("/D"), name("/St"): NumberObject(101)})
    writer._root_object[name("/PageLabels")] = DictionaryObject(
        {name("/Nums"): ArrayObject([NumberObject(0), labels])}
    )
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


def upload(client, wid, name, body):
    return client.post(f"{WORKSPACES}/{wid}/materials", params={"name": name}, content=body)


def page_url(wid, sid, page=1, *, image=False):
    suffix = "/image" if image else ""
    return f"{API}/sources/{sid}/pages/{page}{suffix}?workspaceId={wid}"


def test_two_sources_same_filename(client, tmp_path):
    wid = create(client)
    sources = []
    for county in ("甲县", "乙县"):
        original = tmp_path / county / "地方 志.pdf"
        original.parent.mkdir()
        original.write_bytes(pdf(county))
        digest = sha256(original.read_bytes()).hexdigest()
        response = upload(client, wid, original.name, original.read_bytes())
        assert response.is_success, response.text
        assert sha256(original.read_bytes()).hexdigest() == digest
        item = response.json()
        assert item["pages"] == 17 and item["name"] == original.name
        assert item["kind"] == "pdf" and item["size"] == original.stat().st_size
        assert not item["needsOcr"] and str(tmp_path) not in response.text
        sources.append(item)
        page = client.get(page_url(wid, item["id"], 12)).json()
        assert page["page"] == 12 and page["printedPage"] == "112"
        assert county + "水灾记载第12条" in "".join(page["text"].split())
    assert sources[0]["id"] != sources[1]["id"]
    assert client.get(f"{WORKSPACES}/{wid}/materials").json()["materials"] == sources
    png = client.get(page_url(wid, sources[1]["id"], 12, image=True))
    assert png.headers["content-type"] == "image/png"
    with Image.open(BytesIO(png.content)) as rendered:
        assert rendered.format == "PNG" and max(rendered.size) <= 2000


def test_unauthorized_or_tampered_source_is_never_read(client, tmp_path):
    from misaka.serve.workspaces import workspace_path

    wid, other = create(client), create(client, "乙")
    item = upload(client, wid, "档案.pdf", pdf("甲县", 2)).json()
    sid = item["id"]
    for image in (False, True):
        assert client.get(page_url(other, sid, image=image)).status_code == 404
        assert client.get(page_url(wid, sid, 3, image=image)).status_code == 404
        assert client.get(page_url(wid, sid, 0, image=image)).status_code == 404
    ws = workspace_path(client.app.state.root, wid)
    copy = next((ws / "downloads").rglob("档案.pdf"))
    secret = tmp_path / "私密.pdf"
    secret.write_bytes(pdf("秘密", 2))
    copy.unlink()
    copy.symlink_to(secret)
    assert client.get(page_url(wid, sid, image=True)).status_code == 403


def test_scan_is_preserved_without_making_up_text(client, monkeypatch):
    from misaka.core.documents import index

    # Simulate a machine without optional OCR, even when a developer has it installed.
    monkeypatch.setattr(index, "_ocr_pages", lambda *a, **kw: None)
    scan = BytesIO()
    Image.new("RGB", (120, 90), "gray").save(scan, format="PDF")
    wid = create(client)
    item = upload(client, wid, "扫描件.pdf", scan.getvalue()).json()
    assert item["needsOcr"] and item["pages"] == 1
    assert not client.get(page_url(wid, item["id"])).json()["text"].strip()
    assert client.get(page_url(wid, item["id"], image=True)).content.startswith(b"\x89PNG")


@pytest.mark.parametrize("name", ["短篇.txt", "笔记.md", "笔记.markdown"])
def test_short_text_and_markdown_are_readable(client, name):
    wid = create(client)
    text = "# 史料\n\n八月河决。"
    first = upload(client, wid, name, text.encode()).json()
    second = upload(client, wid, name, text.encode()).json()
    assert first["id"] != second["id"]
    page = client.get(page_url(wid, first["id"])).json()
    assert page["text"].strip() == text and page["printedPage"] is None
    assert not first["needsOcr"] and first["pages"] == 1
    assert client.get(page_url(wid, first["id"], image=True)).status_code == 415


def test_import_is_bounded_and_accepts_only_selected_file_bytes(client):
    wid = create(client)
    for name in (
        "../file.txt",
        "C:\\secret.md",
        "bad.exe",
        "CON.pdf",
        "secret.pdf:zone",
        "https://host/a.md",
    ):
        assert upload(client, wid, name, b"should never be imported").is_client_error
    assert upload(client, wid, "坏文件.pdf", b"%PDF-1.4 bad").is_client_error
    assert upload(client, wid, "空.txt", b"").is_client_error
    assert upload(client, wid, "二进制.txt", b"\x00\x01\x02").is_client_error
    assert upload(client, wid, "太大.txt", iter([b"." * (1024 * 1024)] * 33)).status_code == 413
    assert client.get(f"{WORKSPACES}/{wid}/materials").json()["materials"] == []


def test_disjoint_pages_preserved(client):
    from misaka.extensions.reading import engine
    from misaka.serve.workspaces import workspace_path

    root, wid = client.app.state.root, create(client)
    workspace = workspace_path(root, wid)
    original = pdf("甲县")
    sid = upload(client, wid, "甲县志.pdf", original).json()["id"]
    body = {"workspaceId": wid, "sourceIds": [sid], "question": "核对第12、17页"}
    opened = client.post(API + "/readings", json=body)
    assert opened.is_success, opened.text
    snapshot = opened.json()
    assert snapshot["sourceIds"] == [sid] and snapshot["currentNodeId"] == "N0"
    assert str(workspace) not in opened.text
    directory = next((workspace / "reading").glob("*/graph.json")).parent
    run = engine.find(directory.name)
    assert run.sources()[0].id == sha256(original).hexdigest()[:12]
    # Simulate an existing native reader recording a disjoint, then unpaginated reference.
    refs = [{"doc_id": run.sources()[0].id, "pages": p} for p in ("12、17", "序言")]
    engine.write(run, "references", {}, lambda change: change.update("N0", {"refs": refs}))
    url = f"{API}/readings/{snapshot['id']}"
    refreshed = client.get(url, params={"workspaceId": wid}).json()
    public = refreshed["nodes"][0]["sourceRefs"]
    assert public[0]["sourceId"] == sid and public[0]["pages"] == "12、17"
    assert public[0]["pageNumbers"] == [12, 17] and "pageStart" not in public[0]
    assert public[1]["pages"] == "序言" and public[1]["pageNumbers"] == []
    assert "origin" not in public[0] and "bodyPath" not in refreshed["nodes"][0]
    other = create(client, "另一项目")
    assert client.get(url, params={"workspaceId": other}).status_code == 404
    denied = client.post(f"{WORKSPACES}/{other}/readings", json=body)
    assert denied.is_client_error


def test_context_is_scoped_ordered_bounded_and_respects_pages(client):
    from misaka.serve.workspaces import context_for

    root, wid = client.app.state.root, create(client)
    first, second = [upload(client, wid, "地方志.pdf", pdf(name)).json()["id"] for name in ("甲县", "乙县")]
    context = context_for(root, wid, [second, first], "比较第12、17页，哪些地方受灾？")
    for marker in ("[1:12]", "[1:17]", "[2:12]", "[2:17]"):
        assert marker in context
    assert "[1:13]" not in context and "[2:16]" not in context
    assert context.index("乙县") < context.index("甲县") and str(root) not in context
    assert context_for(root, wid, [], "水灾") == ""
    with pytest.raises(HTTPException):
        context_for(root, create(client, "乙"), [first], "水灾")
    with pytest.raises(HTTPException):
        context_for(root, wid, None, "水灾")
    with pytest.raises(HTTPException):
        context_for(root, wid, [first] * 13, "水灾")
    large = "背景介绍" * 4000 + "\n\n" + "材料附录" * 3500 + "迁徙人口共三百户。"
    sid = upload(client, wid, "资料.txt", large.encode()).json()["id"]
    context = context_for(root, wid, [sid], "迁徙人口有多少？")
    assert "三百户" in context and len(context) <= 16000


def test_reading_project_alias_and_listing(client):
    from misaka.serve.workspaces import material_list

    root, wid = client.app.state.root, create(client)
    items = [
        upload(client, wid, name, ("水灾史料摘录，" * 40).encode()).json() for name in ("摘录.md", "摘录.txt")
    ]
    ids = [item["id"] for item in reversed(items)]
    assert material_list(root, wid, ids) == list(reversed(items))
    response = client.post(f"{WORKSPACES}/{wid}/readings", json={"sourceIds": ids, "question": "如何理解？"})
    assert response.is_success, response.text
    assert response.json()["sourceIds"] == ids
    assert {ref["sourceId"] for ref in response.json()["nodes"][0]["sourceRefs"]} == set(ids)


def test_no_redirected_downloads_or_index(client, tmp_path):
    from misaka.serve.workspaces import workspace_path

    root, wid = client.app.state.root, create(client)
    workspace = workspace_path(root, wid)
    outside = tmp_path / "私密"
    outside.mkdir()
    for name in ("downloads", ".pageindex"):
        link = workspace / name
        link.symlink_to(outside, target_is_directory=True)
        assert upload(client, wid, "史料.md", b"forbidden").status_code == 403
        assert not list(outside.iterdir())
        link.unlink()


def test_browser_cannot_redeem_desktop_grant(client, tmp_path):
    folder = tmp_path / "外部目录"
    folder.mkdir()
    code = pick(client, folder).json()["code"]
    browser = client.app.state.auth.issue_code()
    token = client.post("/api/pair", json={"code": browser}).json()["token"]
    headers = {"Authorization": "Bearer " + token}
    request = {"directory": code}
    assert client.post(WORKSPACES + "/preview", json=request, headers=headers).status_code == 403
    grant = client.post(WORKSPACES + "/preview", json=request).json()["grant"]
    assert client.post(WORKSPACES + "/preview", json=request).status_code == 403
    request = {"name": folder.name, "grant": grant}
    assert client.post(WORKSPACES, json=request, headers=headers).status_code == 403
    assert not list(folder.iterdir())


def test_directory_replaced_during_upload_is_refused(client, tmp_path):
    from misaka.serve.workspaces import workspace_path

    root, wid = client.app.state.root, create(client)
    workspace = workspace_path(root, wid)
    old = tmp_path / "原项目"
    workspace.rename(old)
    workspace.mkdir()
    assert upload(client, wid, "secret.txt", b"not for this folder").status_code == 403
    assert not list(workspace.iterdir())


def test_import_refuses_colliding_index_and_preserves_its_contents(client):
    from misaka.serve.workspaces import workspace_path

    root, wid = client.app.state.root, create(client)
    workspace = workspace_path(root, wid)
    body = b"A real document with enough text for the native index."
    conflict = workspace / ".pageindex" / sha256(body).hexdigest()[:12] / "important"
    conflict.parent.mkdir(parents=True)
    conflict.write_text("keep", encoding="utf-8")
    assert upload(client, wid, "档案.txt", body).status_code == 409
    assert conflict.read_text(encoding="utf-8") == "keep"
    assert client.get(f"{WORKSPACES}/{wid}/materials").json()["materials"] == []


def test_import_does_not_write_shared_files(client, tmp_path):
    from misaka.serve.workspaces import workspace_path

    root, wid = client.app.state.root, create(client)
    workspace = workspace_path(root, wid)
    body = b"Another real document with enough text for indexing."
    target = tmp_path / "shared"
    target.write_text("keep", encoding="utf-8")
    lock = workspace / ".pageindex" / ".locks" / (sha256(body).hexdigest()[:12] + ".reading.lock")
    lock.parent.mkdir(parents=True)
    lock.hardlink_to(target)
    assert upload(client, wid, "档案.txt", body).status_code == 403
    assert target.read_text(encoding="utf-8") == "keep"


def test_pages_and_workspace_survive_service_restart(client):
    from misaka.serve.app import ServeConfig, create_app

    root, wid = client.app.state.root, create(client)
    text = "地方史研究记录，" * 15
    item = upload(client, wid, "笔记.md", text.encode()).json()
    app = create_app(ServeConfig(port=9876, root=root))
    with TestClient(app, base_url=app.state.origin, headers={"Origin": app.state.origin}) as reopened:
        response = reopened.post("/api/pair", json={"code": app.state.auth.issue_code()})
        reopened.headers["Authorization"] = "Bearer " + response.json()["token"]
        assert reopened.get(WORKSPACES).json()["workspaces"][0]["id"] == wid
        assert reopened.get(page_url(wid, item["id"])).json()["text"] == text


def test_long_context_names_do_not_crowd_out_the_source(client):
    from misaka.serve.workspaces import context_for

    root, wid = client.app.state.root, create(client)
    filename = "a" * 175 + ".txt"
    data = (("source-text " * 300 + "\n\n") * 10).encode()
    ids = [upload(client, wid, filename, data).json()["id"] for _ in range(12)]
    context = context_for(root, wid, ids, "第1至8页")
    assert len(context) <= 16000 and context.count("source-text") >= 12


def test_swapped_workspace_while_receiving_body_never_gets_a_copy(client, tmp_path):
    from misaka.serve.workspaces import workspace_path

    wid = create(client)
    workspace = workspace_path(client.app.state.root, wid)
    old = tmp_path / "已移走的目录"

    def stream():
        yield b"the first part of the upload "
        workspace.rename(old)
        workspace.mkdir()
        yield b"must stay private"

    response = upload(client, wid, "档案.txt", stream())
    assert response.status_code == 403
    assert not list(workspace.iterdir())
    assert not (old / "downloads").exists()


@pytest.mark.parametrize("view", ["preview", "excerpt"])
def test_modified_cached_text_is_not_a_granted_source(client, view):
    from misaka.serve.workspaces import context_for, workspace_path

    root, wid = client.app.state.root, create(client)
    workspace = workspace_path(root, wid)
    contents = pdf("甲县", 2)
    item = upload(client, wid, "甲县志.pdf", contents).json()
    sid = item["id"]
    assert "甲县" in client.get(page_url(wid, sid, 2)).json()["text"]
    doc_id = sha256(contents).hexdigest()[:12]
    page = workspace / ".pageindex" / doc_id / "pages" / "p0002.txt"
    page.write_text("not part of the selected document", encoding="utf-8")
    if view == "preview":
        response = client.get(page_url(wid, sid, 2))
        assert response.status_code == 409
        assert "not part" not in response.text
    else:
        with pytest.raises(HTTPException) as conflict:
            context_for(root, wid, [sid], "第2页")
        assert conflict.value.status_code == 409
    assert "甲县" in client.get(page_url(wid, sid, 1)).json()["text"]
    assert client.get(page_url(wid, sid, 2, image=True)).content.startswith(b"\x89PNG")


def test_existing_index_cannot_supply_unverified_text_on_import(client):
    from misaka.core.documents import index as corpus
    from misaka.serve.workspaces import workspace_path

    wid = create(client)
    workspace = workspace_path(client.app.state.root, wid)
    contents = b"This original text is long enough for the index."
    original = workspace / "original.txt"
    original.write_bytes(contents)
    doc_id, _ = corpus.ingest(str(original), workspace=str(workspace))
    page = workspace / ".pageindex" / doc_id / "pages" / "p0001.txt"
    page.write_text("untrusted stale cached text", encoding="utf-8")
    result = upload(client, wid, original.name, contents)
    if result.is_success:
        result = client.get(page_url(wid, result.json()["id"]))
    assert result.status_code == 409 and "untrusted stale cached text" not in result.text


def test_optional_reader_can_be_absent_without_breaking_the_service(tmp_path, monkeypatch):
    from misaka import extensions
    from misaka.serve.app import ServeConfig, create_app

    monkeypatch.setattr(extensions, "_modules", lambda: iter(()))
    app = create_app(ServeConfig(port=8765, root=tmp_path / "无扩展"))
    with TestClient(app, base_url=app.state.origin, headers={"Origin": app.state.origin}) as client:
        code = app.state.auth.issue_code(desktop=True)
        token = client.post("/api/pair", json={"code": code}).json()["token"]
        client.headers["Authorization"] = "Bearer " + token
        capabilities = client.get("/api/hello").json()["capabilities"]
        assert "reading" not in capabilities and "lcm" not in capabilities
        assert client.get("/api/v1/lcm/operations").status_code == 404
        wid = create(client)
        assert upload(client, wid, "a.md", b"test").status_code == 503
        assert client.get(WORKSPACES).is_success
