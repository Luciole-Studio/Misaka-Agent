"""Real board dependencies and workspace-bound native contact sessions."""

import asyncio
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest

from misaka.serve import desk_model, team_actions
from misaka.serve import desk_store as store
from tests.serve.test_desk import Desk, browser


@pytest.fixture
def group(tmp_path, monkeypatch):
    seen = []
    configs = []

    async def inspect():
        cfg = {
            "contextWindow": 16384,
            "maxOutput": 2800,
            "levels": ["auto"],
            "researchDefault": "auto",
            "fingerprint": "b" * 64,
            "endpoint": "http://localhost:4252",
            "isLocal": True,
        }
        alternate = {
            **cfg,
            "contextWindow": 32768,
            "maxOutput": 4096,
            "levels": ["auto", "high"],
            "fingerprint": "c" * 64,
        }
        return SimpleNamespace(
            configured=True,
            sisters=["10031", "10032"],
            sisterModels={"10031": "fixture/model", "10032": "fixture/model"},
            modelCapabilities={"fixture/model": cfg, "fixture/alternate": alternate},
        )

    async def ask(model, prompt, check, config):
        check()
        seen.append(prompt)
        configs.append((model, config))
        await asyncio.sleep(0.02)
        return "回信" + str(len(seen)), 80, False, None, {}

    monkeypatch.setattr(desk_model, "inspect_setup", inspect)
    monkeypatch.setattr(desk_model, "ask", ask)
    root = tmp_path / "服务"
    with browser(root) as client:
        d = Desk(client)
        d.root = root
        d.board = d.path.removesuffix("desk") + "team"
        d.seen = seen
        d.configs = configs
        yield d


def send(d, action, expected=200, **options):
    result = d.client.post(
        d.board, json={"action": action, "requestId": uuid4().hex, **options}
    )
    assert result.status_code == expected, result.text
    return result.json()


def inspect(d):
    res = d.client.get(d.board)
    assert res.status_code == 200, res.text
    return res.json()


def wait(d):
    for _ in range(100):
        current = inspect(d)
        if not current["busy"]:
            return current
        time.sleep(0.03)
    pytest.fail("team operation did not finish")


def deliver(d, member="10031", expected_model="fixture/model", **options):
    msg = {"requestId": uuid4().hex, "member": member, **options}
    preview = send(d, "preview", **msg)
    assert preview["model"] == expected_model
    old = len(d.seen)
    send(d, "execute", approval=preview["approval"], **msg)
    send(d, "execute", approval=preview["approval"], **msg)
    result = wait(d)
    assert len(d.seen) == old + 1
    return result


def test_legacy_team_digest_ignores_new_defaults():
    cmd = team_actions.Create(
        action="create", requestId="legacy", member="10031", title="旧任务"
    )
    legacy = cmd.model_dump()
    legacy.pop("model")
    legacy.pop("generationSettings")
    assert team_actions._digest(cmd) == store.request_digest(legacy)


def test_review_unlocks_native_dependencies_without_automatic_dispatch(group):
    d = group
    first = send(d, "create", member="10031", title="核对分母", body="只谈样本。")[
        "tasks"
    ][0]
    second = send(d, "create", member="10032", title="写作", needs=[first["id"]])[
        "tasks"
    ][0]
    assert second["status"] == "todo"
    send(d, "preview", 409, member="10032", taskId=second["id"])
    assert not d.seen
    current = deliver(d, taskId=first["id"])
    assert (
        current["tasks"][1]["status"] == "review"
        and current["tasks"][0]["status"] == "todo"
    )
    send(d, "review", taskId=first["id"], version=1, feedback="补充限定")
    current = deliver(d, taskId=first["id"])
    assert "补充限定" in d.seen[-1]
    assert current["tasks"][1]["body"] == "只谈样本。"
    assert "## log" not in d.seen[-1] and "last-order:" not in d.seen[-1]
    send(d, "review", 409, taskId=first["id"], version=1)
    current = send(d, "review", taskId=first["id"], version=2)
    assert [t["status"] for t in current["tasks"]] == ["ready", "done"]
    assert len(d.seen) == 2
    deliver(d, member="10032", taskId=second["id"])
    assert "回信2" not in d.seen[-1]
    assert "回信1" not in d.seen[-1]
    send(d, "create", 400, member="10032", title="不存在的依赖", needs=["t_invalid"])


def test_member_messages_have_separate_native_threads_and_explicit_history(group):
    d = group
    first = deliver(d, text="成员甲的私人问题")
    second = deliver(d, member="10032", text="成员乙的问题")
    assert "成员甲" not in d.seen[-1]
    assert first["turns"][0]["sessionId"] != second["turns"][0]["sessionId"]
    last = deliver(d, text="继续说明", carry=True)
    assert "成员甲" in d.seen[-1] and "成员乙" not in d.seen[-1]
    assert last["turns"][0]["sessionId"] == first["turns"][0]["sessionId"]
    send(d, "preview", 409, member="unknown", text="no")
    assert all(item["tokens"] == 80 for item in last["turns"])
    other = Desk(
        d.client,
        d.client.post("/api/v1/workspaces", json={"name": "其他项目"}).json()["id"],
    )
    assert not d.client.get(other.path.removesuffix("desk") + "team").json()["turns"]


def test_created_task_keeps_explicit_member_model_and_generation_settings(group):
    d = group
    created = send(
        d,
        "create",
        member="10031",
        title="核对模型",
        body="只核对指定材料。",
        model="fixture/alternate",
        generationSettings={"reasoning": "high", "contextWindow": 8192, "maxOutput": 1200},
    )
    task = created["tasks"][0]
    assert task["model"] == "fixture/alternate"
    assert not d.seen

    delivered = deliver(d, taskId=task["id"], expected_model="fixture/alternate")
    assert delivered["tasks"][0]["status"] == "review"
    model, config = d.configs[-1]
    assert model == "fixture/alternate"
    assert config["reasoning"] == "high"
    assert config["contextWindow"] == 8192
    assert config["maxOutput"] == 1200


def test_team_overrides_are_per_request_and_invalid_controls_fail_before_dispatch(group):
    d = group
    saved = d.client.post(
        "/api/v1/setup/preferences",
        json={
            "scope": "project",
            "workspaceId": d.id,
            "revision": 0,
            "values": {"generationSettings": {"contextWindow": 4096, "maxOutput": 900}},
        },
    )
    assert saved.status_code == 200, saved.text
    deliver(d, text="沿用项目偏好")
    assert d.configs[-1][0] == "fixture/model"
    assert d.configs[-1][1]["contextWindow"] == 4096
    assert d.configs[-1][1]["maxOutput"] == 900

    deliver(
        d,
        text="仅本次覆盖",
        expected_model="fixture/alternate",
        model="fixture/alternate",
        generationSettings={"reasoning": "high", "contextWindow": 16384, "maxOutput": 1500},
    )
    assert d.configs[-1][0] == "fixture/alternate"
    assert d.configs[-1][1]["reasoning"] == "high"
    assert d.configs[-1][1]["maxOutput"] == 1500

    before = len(d.seen)
    send(
        d,
        "preview",
        409,
        member="10031",
        text="不能悄悄换模型",
        model="fixture/missing",
    )
    send(
        d,
        "preview",
        409,
        member="10031",
        text="不支持的推理",
        generationSettings={"reasoning": "high"},
    )
    assert len(d.seen) == before
