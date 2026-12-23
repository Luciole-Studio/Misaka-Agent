"""Use the real CLI against a bound local HTTP service with no provider configured."""
import asyncio
import json
import socket
import sys
from pathlib import Path

import pytest
import uvicorn

from misaka.serve.app import ServeConfig, create_app


@pytest.mark.asyncio
async def test_cli_and_web_share_goal_over_loopback(tmp_path, monkeypatch):
    import httpx
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
        app=create_app(ServeConfig(port=port,root=tmp_path))
        server=uvicorn.Server(uvicorn.Config(app,log_level="error",access_log=False))
        work=asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(15):
                while not server.started:
                    if work.done():
                        await work
                    await asyncio.sleep(.02)
            async with httpx.AsyncClient(base_url=app.state.origin,headers={"Origin":app.state.origin},trust_env=False) as browser:
                code=app.state.auth.issue_code(desktop=True)
                browser.headers["Authorization"]="Bearer "+(await browser.post("/api/pair",json={"code":code})).json()["token"]
                wid=(await browser.post("/api/v1/workspaces",json={"name":"目标联测"})).json()["id"]

                async def cli(*words):
                    child=await asyncio.create_subprocess_exec(
                        sys.executable,"-B","-m","misaka","goal","--workspace",wid,"--port",str(port),
                        "--json",*words,stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,cwd=Path(__file__).resolve().parents[2])
                    data,err=await asyncio.wait_for(child.communicate((app.state.auth.issue_code()+"\n").encode()),30)
                    assert child.returncode==0,err.decode(errors="replace")
                    return json.loads(data)

                created=await cli("比较两篇史料")
                gid=created["id"]
                url="/api/v1/goals/"+gid
                assert (await browser.get(url)).json()["objective"]=="比较两篇史料"
                edited=await browser.post(url+"/commands",json={"action":"edit","objective":"核对材料版本",
                    "requestId":"edit-1","expectedVersion":created["version"],"expectedAuthVersion":created["authVersion"]})
                assert edited.status_code==200,edited.text
                assert (await cli("show"))["objective"]=="核对材料版本"
                assert not (await cli("clear"))["bound"]
                archived=(await browser.get("/api/v1/goals",params={"workspaceId":wid})).json()
                assert archived["currentId"] is None and archived["goals"][0]["id"]==gid
                await _terminal_import(tmp_path, app, port, browser, wid)
                await _follow_after_terminal_exit(cli, browser, wid, tmp_path, monkeypatch)
        finally:
            server.should_exit=True
            await asyncio.wait_for(work,10)


async def _terminal_import(tmp_path, app, port, browser, other):
    original = tmp_path / "地方志 选读.txt"
    text = "镇志记载本地渡口于八月复航。"
    original.write_text(text, encoding="utf-8")
    code = app.state.auth.issue_code()
    lines = [code, "2", "渡口史", "materials import", str(original), "materials list",
             "materials read", "1", "何时复航？", "list", "exit"]
    child = await asyncio.create_subprocess_exec(
        sys.executable, "-B", "-m", "misaka", "goal", "--port", str(port), "--interactive",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        cwd=Path(__file__).resolve().parents[2],
    )
    out, err = await asyncio.wait_for(child.communicate(("\n".join(lines) + "\n").encode()), 35)
    assert child.returncode == 0, err.decode(errors="replace")
    assert text in out.decode() and "何时复航" in out.decode()
    assert code.encode() not in out + err and str(tmp_path).encode() not in out + err
    projects = (await browser.get("/api/v1/workspaces")).json()["workspaces"]
    wid = next(p["id"] for p in projects if p["name"] == "渡口史")
    assert not (await browser.get(f"/api/v1/workspaces/{other}/materials")).json()["materials"]
    materials = (await browser.get(f"/api/v1/workspaces/{wid}/materials")).json()["materials"]
    assert [m["name"] for m in materials] == [original.name]
    goals = (await browser.get(f"/api/v1/goals?workspaceId={wid}")).json()["goals"]
    assert goals[0]["objective"] == "何时复航？" and not goals[0]["authorizationActive"]


async def _follow_after_terminal_exit(cli, browser, wid, tmp_path, monkeypatch):
    """The service must reach the second request without an attached client or a poll."""
    from misaka.core.research import desk_evidence
    from misaka.serve import desk_model

    release = asyncio.Event()
    revised = asyncio.Event()
    sent = []

    async def offline(*args):
        return None

    async def ask(model, prompt, check):
        check()
        sent.append(prompt)
        if len(sent) == 1:
            await asyncio.wait_for(release.wait(), timeout=30)
            return "名册记载在册一百户，这就是全县人数 [1:1]。"
        revised.set()
        return "一百户仅为在册数，登记范围尚需核实 [1:1]。"

    # An ordinary pending citation no longer warrants a paid follow-up.
    # Supply a localized finding from the reviewer while keeping the actual
    # target selection, grant, scheduling and patch merge in the service.
    inspect_evidence = desk_evidence.evidence

    def reviewed(run, pages, label, body, **kwargs):
        parts, sources, pending = inspect_evidence(run, pages, label, body, **kwargs)
        if "这就是全县人数" in body:
            sources[0]["relation"] = "contradict"
            pending.append("第 1 段 · 关键反证，原文另有其他人员登记。")
        return parts, sources, pending

    monkeypatch.setattr(desk_evidence, "evidence", reviewed)
    monkeypatch.setattr(desk_model, "confirm", offline)
    monkeypatch.setattr(desk_model, "ask", ask)
    path = f"/api/v1/workspaces/{wid}"
    document = await browser.post(path + "/materials", params={"name": "名册.txt"},
                                  content="名册上共登记一百户。其他人员另册登记。".encode())
    document.raise_for_status()
    source = document.json()
    grant = {"materials": [{"sourceId": source["id"], "sourceVersion": source["sourceVersion"],
                            "ranges": [{"first": 1, "last": 1}]}],
             "models": ["local/test"], "tools": ["read"], "mode": "standard", "allowSupplement": True}
    config = tmp_path / "grant.json"
    config.write_text(json.dumps({"authScope": grant, "budgetCap": 3, "closeoutReserve": 1}), encoding="utf8")
    goal = await cli("核对名册的登记范围")
    accepted = await cli("confirm", "--grant", str(config))
    assert accepted["id"] == goal["id"] and accepted["status"] == "running"
    # communicate() has reaped the confirming terminal process before the first reply.
    release.set()
    await asyncio.wait_for(revised.wait(), timeout=15)
    async with asyncio.timeout(15):
        while True:
            result = (await browser.get("/api/v1/goals/" + goal["id"])).json()
            if result["status"] != "running":
                break
            await asyncio.sleep(.05)
    assert len(sent) == result["budgetSpent"] == len(result["runIds"]) == 2
    assert "名册记载在册一百户" in sent[1] and "只复核下列一段" in sent[1]
    read = await cli("research")
    assert read["manuscript"]["id"] == result["runIds"][-1]
    assert "登记范围尚需核实" in read["manuscript"]["body"]
    assert "这就是全县人数" not in read["manuscript"]["body"]
    assert len(sent) == 2
