"""A CLI proposal must share one running native study with the approving GUI."""
from uuid import uuid4

from misaka.config import home
from tests.serve.test_desk import Desk
from tests.serve.test_project_links import COMMAND, connect, pair
from tests.serve.test_research_api import API, RUNS, command, wait

pytest_plugins = ["tests.serve.test_research_api"]


def test_native_cli_plan_gui_approval_and_cli_stop_resume(client,model,tmp_path,monkeypatch):
    folder = tmp_path.parent / (tmp_path.name+"-explicit-cli")
    folder.mkdir()
    (folder/"PROJECT.md").write_text("测试",encoding="utf-8")
    (folder/"cards").mkdir()
    monkeypatch.setattr(home,"default_cli_home",lambda:tmp_path.parent/"other-cli")
    desk = Desk(client)
    for actor in ("10032","10033"):
        assert client.post(API+"/setup/sister",json={"id":actor}).status_code==200
    material = client.post(API+f"/workspaces/{desk.id}/materials",params={"name":"县志.txt"},
                           content="甲县水灾在八月。".encode()).json()
    desk.read()
    link=connect(desk,folder,proposal={"sourceId":material["id"],"first":1,"last":1,"limit":80})
    headers=pair(desk,link)
    def send(action, **opts):
        reply = client.post(COMMAND, headers=headers,
            json={"action":action,"identity":link["identity"],"requestId":uuid4().hex,**opts})
        assert reply.status_code==200,reply.text
        return reply.json()["runs"][0]
    proposal=send("plan",question="水灾发生在几月？",engine="native",mode="standard",planApproval=True)
    rid=proposal["id"]
    assert proposal["driver"]=="native" and proposal["status"]=="planned" and not model.requests
    assert desk.read()["runs"][0]["id"]==rid
    desk.do("approve",runId=rid,planVersion=1)
    url=RUNS+"/"+rid
    wait(client,url,lambda row:row["reviews"])
    assert send("list")["waitingReason"]=="plan_approval"
    send("stop",runId=rid)
    wait(client,url,lambda row:"resume" in row["allowedActions"])
    assert send("list")["status"]=="stopped"
    send("resume",runId=rid)
    next_view=wait(client,url,lambda row:row["reviews"])
    reply=client.post(url+"/commands",json=command(next_view,"approve","paired-approved",review=next_view["reviews"][0]))
    assert reply.status_code==200,reply.text
    wait(client,url,lambda row:row["status"]=="done",timeout=150)
    item=send("list")
    assert item["nativeRunId"]==rid and item["status"] in ("limited","done")
    assert item["used"]==len(model.requests)
