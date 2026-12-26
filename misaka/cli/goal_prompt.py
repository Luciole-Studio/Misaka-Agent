"""Collect explicit human choices from the paired project's public catalog."""
from __future__ import annotations

import asyncio
import sys
from types import SimpleNamespace
from urllib.parse import quote

from misaka.cli.chat import _display_value


class Terminal:
    """Keep human prompts off stdout so command results can still be piped."""

    async def input(self, title):
        print(title, file=sys.stderr, flush=True)
        return input().strip()  # noqa: ASYNC250 - standalone single-task CLI prompt; to_thread(input) blocks non-daemon shutdown on Ctrl-C

    async def select(self, title, choices):
        for index, choice in enumerate(choices, 1):
            print(f"  [{index}] {choice}", file=sys.stderr)
        raw = await self.input(title + "，输入序号，留空取消")
        if not raw:
            return None
        if not raw.isdecimal() or not 1 <= int(raw) <= len(choices):
            raise ValueError("请输入列表中的序号。")
        return choices[int(raw) - 1]

    async def confirm(self, title, detail):
        print(detail, file=sys.stderr)
        return (await self.input(title + "？[y/N]")).lower() in {"y", "yes", "是"}

    def notify(self, message, level):
        print(_display_value(message), file=sys.stderr if level == "error" else sys.stdout, flush=True)


async def choose_project(client, ui):
    endpoint = "/api/v1/workspaces"
    projects = (await asyncio.to_thread(client.request, endpoint))["workspaces"]
    options = [_display_value(f'{n}. {p["name"]} · {p["id"]}') for n, p in enumerate(projects, 1)]
    create = "新建项目"
    choice = await ui.select("连接哪个项目？", [*options, create])
    if not choice:
        return False
    if choice == create:
        name = await ui.input("新项目名称")
        if not name or not name.strip():
            return False
        project = await asyncio.to_thread(client.request, endpoint, {"name": name.strip()})
    else:
        project = projects[options.index(choice)]
    client.workspace = project["id"]
    return True


async def interactive(client):
    """Reuse the human slash commands for a terminal without a chat session."""
    from misaka.cli.goal import slash

    ui = Terminal()
    context = SimpleNamespace(ui=ui)
    try:
        if not client.workspace and not await choose_project(client, ui):
            return 1
        command = slash(client)
        ui.notify("输入目标或命令。project 切换项目，materials import 导入，materials read 查看原文，"
                  "confirm 授权，research 看稿，pending 查待核事项，adopt 版次 采用，graph 研究图，export 导出，exit 退出。", "info")
        while True:
            raw = (await ui.input("/goal")).strip()
            if raw in ("exit", "/exit"):
                return 0
            if raw == "/goal" or raw.startswith("/goal "):
                raw = raw[5:].lstrip()
            if raw == "confirm json":
                ui.notify("脚本授权请使用非交互命令的 --grant 选项。", "error")
                continue
            await command(raw, context)
    except (EOFError, KeyboardInterrupt):
        return 0


def _interval(value, pages):
    start, sep, end = value.strip().partition("-")
    if not start.isdecimal() or (sep and not end.isdecimal()):
        raise ValueError("请输入页码或连续页段，例如 2 或 2-5。")
    first, last = int(start), int(end if sep else start)
    if not 1 <= first <= last <= pages:
        raise ValueError(f"该材料只有 {pages} 页，请核对所选页段。")
    return {"first": first, "last": last}


async def confirm(client, ui, *, native=False, gid=None, request_id=None, closeout=None):
    """Freeze what the human sees, including the selected goal, until the POST."""
    current = await asyncio.to_thread(client.execute, ["show"], gid=gid)
    if current["status"] not in {"waiting_decision", "paused", "blocked"} or current["unknownReceipts"]:
        raise ValueError("当前目标无法授权，请查看目标状态和未确认回执。")
    hello = await asyncio.to_thread(client.request, "/api/hello")
    if native and "goalNative" not in hello["capabilities"]:
        raise ValueError("本机服务不支持原生研究，请升级服务。")
    wid = quote(client.workspace, safe="")
    setup = await asyncio.to_thread(client.request, "/api/v1/setup?workspaceId=" + wid)
    prefs = setup.get("preferences") or {}
    if prefs.get("localOnly"):
        raise ValueError("本项目仅供本机阅读，不能交给模型。")
    model = setup.get("coordinatorModel")
    if not setup.get("configured") or not model:
        raise ValueError("请先配置总管模型。")
    members = setup["sisters"] if native else []
    if native and not members:
        raise ValueError("原生研究需要配置协作者。单人研究可用 /goal confirm。")
    mapping = {m: setup["sisterModels"].get(m) for m in members}
    if not all(mapping.values()):
        raise ValueError("请先为协作者配置接收模型。")
    models = list(dict.fromkeys([model, *mapping.values()]))
    caps = setup.get("modelCapabilities") or {}
    bindings = {ref: caps.get(ref, {}).get("fingerprint") for ref in models}
    if not all(bindings.values()):
        raise ValueError("无法确认模型接收地址，请检查模型设置和本机服务版本。")
    workspace = "/api/v1/workspaces/" + wid
    catalog = await asyncio.to_thread(client.request, workspace + "/materials")
    blocked = (await asyncio.to_thread(client.request, workspace + "/desk")).get("localOnly", [])
    docs = [d for d in catalog["materials"] if d["id"] not in blocked and d.get("sourceVersion") and d["pages"]]
    if not docs:
        raise ValueError("项目中没有可选交的材料。可用 /goal materials import 导入并核对原文权限。")
    materials, labels = [], []
    while docs:
        choices = [_display_value(f'{i}. {doc["name"]} · {doc["pages"]} 页') for i, doc in enumerate(docs, 1)]
        if materials:
            choices.insert(0, "完成选择")
        choice = await ui.select("选择要交给研究的材料", choices)
        if choice is None:
            return
        if materials and choice == choices[0]:
            break
        doc = docs.pop(choices.index(choice) - int(bool(materials)))
        if doc["pages"] == 1:
            span = {"first": 1, "last": 1}
        else:
            raw = await ui.input(_display_value(f'{doc["name"]} · 选交页码或页段，例如 2 或 2-5'))
            if not raw:
                return
            span = _interval(raw, doc["pages"])
        materials.append({"sourceId": doc["id"], "sourceVersion": doc["sourceVersion"], "ranges": [span]})
        labels.append(f'{doc["name"]} · {span["first"]}-{span["last"]} 页 · {doc["sourceVersion"][:12]}')
    mode = "standard"
    if native and len(members) >= 2:
        choice = await ui.select("研究方式", ["普通研究", "深度研究"])
        if choice is None:
            return
        mode = "deep" if choice == "深度研究" else "standard"
    cap = await ui.input(f'目标累计调用上限，已用 {current["budgetSpent"]} 次')
    if not cap:
        return
    reserve = await ui.input("留给收尾的调用次数")
    if not reserve:
        return
    if not cap.isdecimal() or not reserve.isdecimal() or int(cap) <= current["budgetSpent"] + int(reserve):
        raise ValueError("请用整数填写额度，上限需大于已用与收尾预留之和。")
    scope = {"materials": materials, "tools": ["read"], "mode": mode, "models": models,
             "modelFingerprints": bindings, "members": members, "memberModels": mapping,
             "allowSupplement": True}
    if native:
        scope["engine"] = "native"
    detail = [current["objective"], *current.get("acceptance", []), *current.get("requiredAnswers", []),
              ("原生深度研究" if mode == "deep" else "原生普通研究") if native else "单人研究",
              *labels, f"总管 · {model}", *(f"{m} · {ref}" for m, ref in mapping.items())]
    for ref in models:
        endpoint = setup.get("modelCapabilities", {}).get(ref, {}).get("endpoint")
        if endpoint:
            detail.append(f"{ref} · {endpoint}")
    detail.extend(["仅允许读取以上页段，在范围内自动补查与修订。",
                   f'累计上限 {cap} 次，已用 {current["budgetSpent"]} 次，收尾预留 {reserve} 次。'])
    first = (current["authVersion"] == 1 and not current.get("authScope")
             and not current.get("runIds") and not current["budgetSpent"])
    available = not native and int(reserve) > 0 and "goalCloseout" in hello["capabilities"]
    if closeout and not available:
        raise ValueError("自动收尾需要支持此功能的本机服务、单人研究和正数预留。")
    if available and (closeout is True or (closeout is None and first)):
        scope["allowCloseout"] = True
        detail.append("终稿因长度截断时，允许原总管从预留中使用一次调用断点续写。若要关闭请取消并用 confirm basic。")
    elif available:
        detail.append("本次不自动使用收尾预留。如需开启请取消并用 confirm closeout。")
    if not await ui.confirm("确认研究授权并开始", _display_value("\n".join(detail))):
        return
    grant = {"authScope": scope, "budgetCap": int(cap), "closeoutReserve": int(reserve)}
    return await asyncio.to_thread(client.execute, ["confirm"], gid=gid, request_id=request_id,
                                   grant=grant, reviewed=current)
