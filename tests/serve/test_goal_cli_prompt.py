"""Pair a terminal with a real project and authorize without asking for JSON."""
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from misaka.cli import goal
from misaka.serve import desk_model
from tests.serve.test_goal_execution import control, wait

pytest_plugins = ["tests.serve.test_desk"]


class Prompt:
    def __init__(self, *answers, before_confirm=None):
        self.answers = iter(answers)
        self.before_confirm = before_confirm
        self.notifications = []
        self.summary = None

    async def input(self, *_):
        return next(self.answers)

    async def select(self, title, options):
        index = next(self.answers)
        return None if index is None else options[index]

    async def confirm(self, title, detail):
        self.summary = detail
        if self.before_confirm:
            self.before_confirm()
        return next(self.answers)

    def notify(self, message, level):
        self.notifications.append((message, level))


def paired(desk, monkeypatch, *, fingerprint="a" * 64):
    caps = {"local/test": {"endpoint": "http://localhost", "contextWindow": 32000, "maxOutput": 4096,
                           "researchDefault": "auto", "levels": [], "fingerprint": fingerprint}}

    async def resolve(*_args):
        return caps

    ask = desk_model.ask

    async def generate(model, prompt, check, config):
        assert config["fingerprint"] == fingerprint
        return await ask(model, prompt, check)

    monkeypatch.setattr(desk_model, "confirm", resolve)
    monkeypatch.setattr(desk_model, "ask", generate)

    class Local(goal.Client):
        def __init__(self, port, code, workspace):
            self.workspace = workspace

        def request(self, path, body=None):
            if path == "/api/v1/setup?workspaceId=" + workspace_id:
                return {"configured": True, "coordinatorModel": "local/test", "sisters": [],
                        "sisterModels": {}, "modelCapabilities": caps}
            c = desk.client
            response = c.get(path) if body is None else c.post(path, json=body)
            if response.status_code >= 400:
                raise ValueError(response.json()["error"])
            return response.json()
    workspace_id = desk.id
    Local.capabilities = caps
    monkeypatch.setattr(goal, "Client", Local)
    return Local(1, "", desk.id)


@pytest.mark.asyncio
async def test_confirm_only_selected_pages_then_open_current_draft(desk, fake_model, monkeypatch, tmp_path):
    client = paired(desk, monkeypatch)
    created = client.execute(["哪些人登记了？"])
    # Select the sample, one continuous range, one send plus one held back.
    ui = Prompt("1", desk.id, "code", 0, "2-3", "2", "1", True)
    cmd = goal.slash()
    await cmd("connect", SimpleNamespace(ui=ui))
    await cmd("confirm", SimpleNamespace(ui=ui))
    assert ui.notifications[-1][1] == "info", ui.notifications
    assert all(s in ui.summary for s in ("哪些人登记了？", "2-3", "local/test", "预留"))
    item = wait(desk, created["id"])
    assert item["authScope"]["materials"][0]["ranges"] == [{"first": 2, "last": 3}]
    assert item["authScope"]["allowCloseout"] and "断点续写" in ui.summary
    calls, _ = fake_model
    assert item["budgetSpent"] == 1 and len(calls) == 1
    assert "外来流民" not in calls[0][1]
    result = client.execute(["research"])
    assert "领粮九十户" in goal.describe(result)
    assert "draft" not in result and "notes" not in result
    run_id = result["manuscript"]["id"]
    pending = client.execute(["pending", run_id, "1"])["manuscript"]
    assert pending["pending"] and "body" not in pending
    assert client.execute(["adopt", "1"])["adopted"] == 1
    adopted = client.execute(["research", run_id, "1"])["manuscript"]
    assert adopted["adopted"] and adopted["pending"] == pending["pending"]
    assert client.execute(["show"])["verifiedAnswers"] == []
    with pytest.raises(ValueError):
        client.execute(["adopt", run_id, "2"])
    with pytest.raises(ValueError):
        client.execute(["adopt", "not-my-study", "1"])
    monkeypatch.chdir(tmp_path)
    doc = client.execute(["export", "word", run_id, "1"])
    sources = client.execute(["export", "sources"])
    with ZipFile(doc["exported"]) as word:
        xml = word.read("word/document.xml").decode()
        assert "领粮九十户" in xml and "待核事项" in xml and "作者已采用" in xml
    with ZipFile(sources["exported"]) as bundle:
        assert "外来流民" not in bundle.read("sources.json").decode()
        assert "领粮九十户" in bundle.read("manuscript.md").decode()
    assert len(calls) == 1


@pytest.mark.parametrize("change", ["edit", "switch", "cancel", "invalid"])
@pytest.mark.asyncio
async def test_confirmation_cannot_approve_unseen_goal_or_range(desk, fake_model, monkeypatch, change):
    client = paired(desk, monkeypatch)
    g = client.execute(["原问题"])

    def alter():
        if change == "switch":
            client.execute(["另一项研究"])
        if change == "edit":
            control(desk, g, "edit", objective="改后的问题")

    ui = Prompt("1", desk.id, "code", 0, "2-9" if change == "invalid" else "2-3",
                "2", "1", change != "cancel", before_confirm=alter)
    cmd = goal.slash()
    await cmd("connect", SimpleNamespace(ui=ui))
    await cmd("confirm", SimpleNamespace(ui=ui))
    assert not any(row["authorizationActive"] for row in client.execute(["list"])["goals"])
    assert not fake_model[0]
    if change != "cancel":
        assert ui.notifications[-1][1] == "error"


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["missing", "redirect"])
async def test_same_model_name_cannot_redirect_approved_pages(desk, fake_model, monkeypatch, change):
    client = paired(desk, monkeypatch, fingerprint="" if change == "missing" else "a" * 64)
    created = client.execute(["核对名册"])

    def redirect():
        client.capabilities["local/test"].update(endpoint="http://other", fingerprint="b" * 64)

    ui = Prompt("1", desk.id, "code", 0, "2-3", "2", "1", True, before_confirm=redirect)
    cmd = goal.slash()
    await cmd("connect", SimpleNamespace(ui=ui))
    await cmd("confirm", SimpleNamespace(ui=ui))
    item = wait(desk, created["id"])
    if change == "missing":
        assert ui.summary is None and not item["authorizationActive"]
    else:
        assert item["status"] == "blocked" and "接收地址" in item["blocker"]
    assert item["budgetSpent"] == 0 and not fake_model[0]


def test_text_display_does_not_replay_terminal_controls():
    data = {"manuscript": {"number": 1, "id": "x", "body": "\x1b[31m原文\x1b[0m", "status": "done"}}
    shown = goal.describe(data)
    assert "原文" in shown and "\x1b" not in shown
    assert "\x1b" in data["manuscript"]["body"]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode, approved", [("basic", False), ("closeout", True)])
async def test_author_can_choose_whether_to_use_the_reserve(desk, fake_model, monkeypatch, mode, approved):
    client = paired(desk, monkeypatch)
    created = client.execute(["核对登记范围"])
    ui = Prompt("1", desk.id, "code", 0, "2-3", "2", "1", True)
    cmd = goal.slash()
    await cmd("connect", SimpleNamespace(ui=ui))
    await cmd("confirm " + mode, SimpleNamespace(ui=ui))
    item = wait(desk, created["id"])
    assert item["authScope"].get("allowCloseout", False) is approved
    assert ("断点续写" in ui.summary) is approved
    assert item["budgetSpent"] == len(fake_model[0]) == 1


@pytest.mark.asyncio
async def test_choose_project_and_keep_natural_question(desk, monkeypatch):
    client = paired(desk, monkeypatch)
    ui = Prompt("1", "", "code", 0)
    question = "How does Nora's view change?\nCompare the two acts."
    cmd = goal.slash()
    await cmd("connect", SimpleNamespace(ui=ui))
    await cmd(question, SimpleNamespace(ui=ui))
    assert ui.notifications[-1][1] == "info"
    assert client.execute(["show"])["objective"] == question


@pytest.mark.parametrize("action", ["materials", "project", "connect"])
def test_interactive_commands_never_create_an_objective_from_a_path(desk, monkeypatch, action):
    client = paired(desk, monkeypatch)
    with pytest.raises(ValueError, match="interactive"):
        client.execute([action, "import", "private.txt"])
    assert not client.execute(["list"])["goals"]
    with pytest.raises(SystemExit) as exc:
        goal.run(["--port", "1", "--workspace", desk.id, action, "import", "private.txt"])
    assert exc.value.code == 2
    assert client.execute(["create", action, "study"])["objective"] == action + " study"
