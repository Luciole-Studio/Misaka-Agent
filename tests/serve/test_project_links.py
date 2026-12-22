"""Two user interfaces, one native research, no unpaired project or personal profile."""

import sqlite3
from contextlib import closing
from uuid import uuid4

import pytest

from misaka.config import home
from misaka.core.platform import tasks
from misaka.core.research import runs
from misaka.serve import desk_model
from tests.serve.test_desk import Desk, browser, fake_model  # noqa: F401

COMMAND = "/api/v1/project-link/command"


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv(home.ENV_HOME, str(tmp_path / "desktop"))
    monkeypatch.setattr(home, "default_cli_home", lambda: tmp_path / "cli")
    path = tmp_path / "已有 CLI 项目"
    path.mkdir()
    (path / "PROJECT.md").write_text("不运行这里的任何脚本", encoding="utf8")
    (path / "cards").mkdir()
    with browser(tmp_path / "catalog") as c:
        desk = Desk(c)
        desk.do("sample")
        desk.do(
            "note",
            sourceId=desk.state["sampleId"],
            page=5,
            quote="流民",
            text="勿发Q7X",
            question="私问Z9",
        )
        yield desk, path


def link_path(desk):
    return f"/api/v1/workspaces/{desk.id}/project-link"


def preview(desk, path):
    c = desk.client
    manager = c.app.state.auth.issue_manager()
    ticket = c.post(
        "/api/v1/workspaces/pick",
        json={"directory": str(path)},
        headers={"Authorization": "Bearer " + manager},
    ).json()["code"]
    result = c.post(link_path(desk), json={"action": "preview", "directory": ticket})
    assert result.status_code == 200, result.text
    return result.json()


def connect(desk, path, **data):
    info = preview(desk, path)
    result = desk.client.post(
        link_path(desk),
        json={
            "action": "connect",
            "grant": info["grant"],
            "fingerprint": info["fingerprint"],
            "version": desk.state["revision"],
            **data,
        },
    )
    assert result.status_code == 200, result.text
    return result.json()["link"]


def pair(d, link):
    c = d.client
    issued = c.post(link_path(d), json={"action": "issue", "linkId": link["id"]}).json()
    code = issued["code"].split("-", 1)[1]
    res = c.post("/api/pair", json={"code": code})
    assert c.post("/api/pair", json={"code": code}).status_code == 401
    return {"Authorization": "Bearer " + res.json()["token"]}


def test_restricted_link_and_disconnect(project):
    d, path = project
    first = d.plan(question="公开的问题")
    other = d.plan(question="不分享Z8")
    link = connect(d, path, runIds=[first])
    headers = pair(d, link)
    c = d.client
    assert c.get(d.path, headers=headers).status_code == 403
    assert c.get(link_path(d), headers=headers).status_code == 403
    body = {"action": "list", "identity": link["identity"], "requestId": uuid4().hex}
    res = c.post(COMMAND, json=body, headers=headers)
    assert res.status_code == 200, res.text
    assert [r["id"] for r in res.json()["runs"]] == [first]
    assert all(s not in res.text for s in ("勿发Q7X", "私问Z9", other, "Z8"))
    assert (
        c.post(COMMAND, json={**body, "identity": "wrong"}, headers=headers).status_code
        == 403
    )
    assert (
        c.post(
            COMMAND, json={**body, "action": "verify", "runId": other}, headers=headers
        ).status_code
        == 403
    )
    assert (
        c.post(
            link_path(d), json={"action": "disconnect", "linkId": link["id"]}
        ).status_code
        == 200
    )
    assert c.post(COMMAND, json=body, headers=headers).status_code == 403
    assert len(d.read()["runs"]) == 2


@pytest.mark.usefixtures("fake_model")
def test_command_plan_desktop_approval_resume_and_receipts(
    project, request, monkeypatch
):
    d, path = project
    calls, _ = request.getfixturevalue("fake_model")
    link = connect(
        d,
        path,
        proposal={"sourceId": d.state["sampleId"], "first": 5, "last": 5, "limit": 2},
    )
    headers = pair(d, link)
    c = d.client

    def invoke(data):
        return c.post(
            COMMAND, json={"identity": link["identity"], **data}, headers=headers
        )

    plan = {"action": "plan", "question": "哪些人未入册？", "requestId": uuid4().hex}
    res = invoke(plan)
    assert res.status_code == 200, res.text
    rid = res.json()["runs"][0]["id"]
    assert (
        invoke(plan).json()["recorded"]
        and invoke({**plan, "question": "其他问题"}).status_code == 409
    )
    assert [r["id"] for r in d.read()["runs"]] == [rid] and calls == []
    original = desk_model.ask

    async def fail_before_send(*a, **kw):
        raise desk_model.Unsent("test")

    monkeypatch.setattr(desk_model, "ask", fail_before_send)
    d.do("approve", runId=rid)
    assert d.finish(rid)["status"] == "interrupted"
    assert d.run["used"] == 0
    monkeypatch.setattr(desk_model, "ask", original)
    resume = {"action": "resume", "runId": rid, "requestId": uuid4().hex}
    result = invoke(resume)
    assert result.status_code == 200, result.text
    d.finish(rid)
    assert d.run["nativeRunId"] == rid and len(calls) == 1
    assert invoke(resume).json()["recorded"] and len(calls) == 1
    assert invoke({**resume, "requestId": uuid4().hex}).status_code == 409
    proof = invoke({"action": "verify", "runId": rid, "requestId": uuid4().hex}).json()
    study = proof["runs"][0]
    assert proof["sourcesVerified"] and study["remaining"] == 1
    assert study["receipts"][-1]["taskId"] == d.run["receipts"][-1]["taskId"]
    assert study["receipts"][-1]["pages"] == [5]
    assert "Q7X" not in str(proof) and "Q7X" not in str(calls)
    with closing(sqlite3.connect(c.app.state.root / "workspaces.db")) as db:
        assert db.execute(
            "SELECT run_id,status FROM desktop_research_calls"
        ).fetchall() == [(rid, "confirmed")]


def test_native_history_is_exact_and_never_upgraded_in_place(project):
    d, path = project
    board = home.path("db", home.default_cli_home())
    with closing(tasks.connect(str(board))) as db:
        rid = runs.create(db, workspace=path, question="旧版项目问题")["id"]
        runs.create(db, workspace=path.parent, question="其他项目应隔离")
    info = preview(d, path)
    assert info["history"]["format"] == "current" and info["history"]["active"] == 1
    assert "旧版项目问题" not in str(info)
    link = connect(d, path, history=True)
    result = d.client.get(link_path(d)).json()
    assert result["history"]["records"][0]["id"] == rid and "其他项目" not in str(
        result
    )
    with closing(sqlite3.connect(board)) as db:
        db.execute("UPDATE schema_migrations SET version=1 WHERE component='research'")
        db.commit()
    res = d.client.post(link_path(d), json={"action": "archive", "linkId": link["id"]})
    assert res.json()["archive"]["format"] == "legacy"
    assert res.json()["archive"]["records"][0]["id"] == rid
    assert d.client.post(
        link_path(d), json={"action": "disconnect", "linkId": link["id"]}
    ).json()["archive"]
    with closing(sqlite3.connect(board)) as db:
        assert (
            db.execute(
                "SELECT max(version) FROM schema_migrations WHERE component='research'"
            ).fetchone()[0]
            == 1
        )


def test_real_cli_selects_scoped_project_and_reads_gui_delivery(tmp_path, monkeypatch):
    import json
    import os
    import socket
    import subprocess
    import sys
    import threading
    import time

    import uvicorn
    from starlette.testclient import TestClient

    from misaka.serve.app import ServeConfig, create_app

    path = tmp_path / "CLI project"
    (path / "cards").mkdir(parents=True)
    (path / "PROJECT.md").write_text(
        "Only project metadata is readable.", encoding="utf8"
    )
    cli = tmp_path / "cli"
    monkeypatch.setenv(home.ENV_HOME, str(tmp_path / "desktop"))
    monkeypatch.setattr(home, "default_cli_home", lambda: cli)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        app = create_app(
            ServeConfig(port=sock.getsockname()[1], root=tmp_path / "scope")
        )
        server = uvicorn.Server(
            uvicorn.Config(app, access_log=False, log_level="error", lifespan="off")
        )
        runner = threading.Thread(
            target=server.run, kwargs={"sockets": [sock]}, daemon=True
        )
        runner.start()
        try:
            for _ in range(500):
                if server.started:
                    break
                time.sleep(0.01)
            assert server.started
            with TestClient(
                app, base_url=app.state.origin, headers={"Origin": app.state.origin}
            ) as c:
                c.headers["Authorization"] = "Bearer " + app.state.auth.exchange(
                    app.state.auth.issue_code(desktop=True)
                )
                d = Desk(c)
                d.do("sample")
                link = connect(
                    d,
                    path,
                    proposal={
                        "sourceId": d.state["sampleId"],
                        "first": 2,
                        "last": 6,
                        "limit": 0,
                    },
                )

                def invoke(*args):
                    code = c.post(
                        link_path(d), json={"action": "issue", "linkId": link["id"]}
                    ).json()["code"]
                    env = {
                        k: v
                        for k, v in os.environ.items()
                        if k.upper() in ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP")
                    }
                    env.update(
                        {
                            home.ENV_HOME: str(cli),
                            "MISAKA_OFFLINE": "1",
                            "MISAKA_TELEMETRY": "0",
                        }
                    )
                    result = subprocess.run(
                        [
                            sys.executable,
                            "-B",
                            "-I",
                            "-X",
                            "utf8",
                            "-m",
                            "misaka",
                            "research",
                            "--desk",
                            "--json",
                            *args,
                        ],
                        cwd=path,
                        input=code + "\n",
                        text=True,
                        encoding="utf8",
                        capture_output=True,
                        timeout=50,
                        env=env,
                        check=False,
                    )
                    assert result.returncode == 0, result.stderr
                    assert code not in result.stdout + result.stderr
                    return json.loads(result.stdout)["runs"][0]

                rid = invoke("哪些人未入册？")["id"]
                assert d.read()["runs"][0]["id"] == rid
                d.do("approve", runId=rid)
                d.finish(rid)
                final = invoke("verify", rid)
                assert (
                    final["id"] == rid and final["evidence"] and final["remaining"] == 0
                )
        finally:
            server.should_exit = True
            runner.join(timeout=10)


def test_frozen_cli_report_migration_is_opt_in_local_versioned_and_duplicate_safe(
    project,
):
    d, path = project
    board = home.path("db", home.default_cli_home())
    with closing(tasks.connect(str(board))) as db:
        run = runs.create(db, workspace=path, question="待核的稿件")
        rid = run["id"]
        body = "这是作者要核对的研究结论。\napi_key=demo-value\n"
        runs.write_text(db, rid, "final", "Final", runs.run_path(run, "final.md"), body)
        artifact = runs.artifacts(db, rid, kind="final")[0]
        runs.set_state(db, rid, status="done", final_artifact=artifact["id"])
    link = connect(d, path, history=True)
    url = link_path(d) + "/report"
    data = {"action": "preview", "runId": rid, "linkId": link["id"]}
    info = d.client.post(url, json=data)
    assert info.status_code == 200, info.text
    record = info.json()
    assert not record["sourceId"] and "demo-value" not in record["body"]
    assert "作者" in record["body"] and record["originalDigest"] == artifact["sha256"]
    payload = {
        **data,
        "action": "import",
        "digest": record["digest"],
        "originalDigest": record["originalDigest"],
    }
    assert d.client.post(url, json={**payload, "digest": "0" * 64}).status_code == 409
    copied = d.client.post(url, json=payload)
    assert copied.status_code == 200, copied.text
    sid = copied.json()["sourceId"]
    assert d.client.post(url, json=payload).json()["sourceId"] == sid
    assert sid in d.read()["localOnly"] and not d.state["runs"]
    assert (path / runs.run_path(run, "final.md")).read_text(encoding="utf8") == body
    (path / runs.run_path(run, "final.md")).write_text(
        "未经登记的改写", encoding="utf8"
    )
    assert d.client.post(url, json=payload).status_code == 409
