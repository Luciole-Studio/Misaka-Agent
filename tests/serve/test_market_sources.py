"""A fake loopback library serves a real test PDF. Nothing reads the user's Zotero."""

import httpx
import pytest

from misaka.serve import market_sources
from tests.serve.test_desk import Desk, browser
from tests.serve.test_reading import pdf


@pytest.fixture
def endpoint(tmp_path):
    with browser(tmp_path / "工作台") as client:
        desk = Desk(client)
        yield client, desk, f"/api/v1/workspaces/{desk.id}/market"


def test_zotero_library_selection_privacy_versions_and_disconnect(
    endpoint, monkeypatch, tmp_path
):
    client, desk, path = endpoint
    selected = tmp_path / "storage" / "ATTACH01" / "地方 志.pdf"
    selected.parent.mkdir(parents=True)
    selected.write_bytes(pdf("青溪"))
    item = {
        "key": "BOOK0001",
        "version": 6,
        "data": {"title": "水灾记载", "itemType": "book", "date": "1905"},
    }
    attachment = {
        "key": "ATTACH01",
        "version": 2,
        "data": {
            "parentItem": "BOOK0001",
            "filename": selected.name,
            "contentType": "application/pdf",
            "itemType": "attachment",
            "linkMode": "imported_file",
        },
    }
    annotation = {
        "key": "HILITE01",
        "version": 1,
        "data": {
            "parentItem": "ATTACH01",
            "itemType": "annotation",
            "annotationText": "河水暴涨",
            "annotationComment": "私注Z-7",
            "annotationPosition": '{"pageIndex":4}',
        },
    }
    other = {
        **annotation,
        "key": "HILITE02",
        "data": {**annotation["data"], "annotationComment": "未选的猜想"},
    }
    rows = {
        "collections": [{"key": "FOLDER01", "data": {"name": "课题材料"}}],
        "collections/FOLDER01/items/top": [item],
        "items/BOOK0001": item,
        "items/BOOK0001/children": [attachment],
        "items/ATTACH01": attachment,
        "items/ATTACH01/children": [annotation, other],
    }
    requests = []

    def respond(req):
        assert req.method == "GET" and str(req.url).startswith(market_sources.ZOTERO)
        assert "authorization" not in req.headers
        if requests:
            assert req.headers.get("Zotero-Server-ID") == "local-1"
        requests.append(req)
        name = req.url.path.removeprefix("/api/users/0/")
        headers = {"Zotero-Server-ID": "local-1"}
        if name == "items/ATTACH01/file/view/url":
            return httpx.Response(200, text=selected.as_uri(), headers=headers)
        return httpx.Response(200, json=rows[name], headers=headers)

    original = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: original(**kw, transport=httpx.MockTransport(respond)),
    )
    session = ""

    def send(action, code=200, **body):
        result = client.post(
            path + "/zotero", json={"action": action, "session": session, **body}
        )
        assert result.status_code == code, result.text
        return result.json()

    send("list", 409)
    assert not requests
    info = send("connect")
    session = info["session"]
    collection = info["collections"][0]["key"]
    assert send("list", collection=collection)["entries"][0]["title"] == "水灾记载"
    assert send("files", item="BOOK0001")["attachments"][0]["name"] == selected.name
    assert len(send("notes", attachment="ATTACH01")["notes"]) == 2
    args = {
        "item": "BOOK0001",
        "attachment": "ATTACH01",
        "version": 2,
        "itemVersion": 6,
        "annotations": {"HILITE01": 1},
    }
    send("import", 409, **{**args, "version": 1})
    result = send("import", **args)
    assert not result["reused"] and result["annotations"] == 1
    assert send("import", **args)["reused"]
    notes = desk.read()["notes"]
    assert len(notes) == 1 and notes[0]["page"] == 5 and notes[0]["text"] == "私注Z-7"
    assert "未选的猜想" not in str(notes)
    history = client.get(path + "/origins").json()["records"]
    assert len(history) == 1 and history[0]["item"]["key"] == "BOOK0001"
    assert "storage" not in str(history)
    assert not send("check", digest=history[0]["digest"], **args)["changed"]
    selected.write_bytes(pdf("临河"))
    assert send("check", digest=history[0]["digest"], **args)["changed"]
    latest = send("import", **args)
    assert latest["id"] != result["id"]
    send("disconnect")
    count = len(requests)
    send("import", 409, **args)
    assert count == len(requests)
    assert (
        "青溪"
        in client.get(
            f"/api/v1/sources/{result['id']}/pages/5?workspaceId={desk.id}"
        ).json()["text"]
    )


def test_folder_explicit_upload_keeps_versions(endpoint):
    client, desk, path = endpoint
    upload = path + "/folder/" + ("a" * 64) + "/materials?name=book.md"
    first = client.post(upload, content="甲县志水灾记录".encode()).json()
    assert not first["reused"]
    assert (
        client.post(upload, content="甲县志水灾记录".encode()).json()["id"]
        == first["id"]
    )
    desk.do("privacy", sourceId=first["id"], localOnly=True)
    second = client.post(upload, content="甲县志水灾记录修订".encode()).json()
    assert second["id"] != first["id"]
    assert second["localOnly"] and set(desk.read()["localOnly"]) == {
        first["id"],
        second["id"],
    }
    history = client.get(path + "/origins").json()["records"]
    assert [h["sourceId"] for h in history] == [second["id"], first["id"]]
    assert not desk.read()["runs"]


def test_loopback_is_the_only_destination_and_no_arbitrary_paths(endpoint, tmp_path):
    from starlette.exceptions import HTTPException

    client, _, path = endpoint
    assert (
        client.post(
            path + "/zotero", json={"action": "connect", "url": "https://example.org/"}
        ).status_code
        == 400
    )
    for uri in (
        tmp_path.as_uri() + "/doc.pdf",
        "https://example.org/",
        "file://example.org/storage/ATTACH01/doc.pdf",
    ):
        with pytest.raises(HTTPException):
            market_sources._file_uri(uri, "ATTACH01", "doc.pdf")
