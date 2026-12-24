"""Human-only client for the paired local service. No provider credentials in CLI arguments."""
from __future__ import annotations

import argparse
import asyncio
import base64
import getpass
import http.client
import json
import os
import secrets
import shlex
import sys
from pathlib import Path
from urllib.parse import quote

API = "/api/v1/goals"
INTERACTIVE_COMMANDS = {"connect", "materials", "project"}
CONFIRM_MODES = {"native": {"native": True}, "basic": {"closeout": False}, "closeout": {"closeout": True}}
READ_ACTIONS = {"list", "show", "research", "graph", "pending", "export"}
ACTIONS = READ_ACTIONS | {"adopt", "edit", "confirm", "pause", "resume", "stop", "clear", "revoke", "verify"}


def _edition(args, ids, *, required=False):
    if not ids:
        raise ValueError("当前目标尚未启动研究。")
    args = list(args)
    rid = ids[-1]
    if args and not args[0].isdecimal():
        rid = args.pop(0)
    if rid not in ids:
        raise ValueError("研究编号不属于此目标。")
    if not args and not required:
        return rid, None
    if len(args) != 1 or not args[0].isdecimal() or int(args[0]) < 1:
        raise ValueError("请填写研究编号（可选）和正整数版次。")
    return rid, int(args[0])


class Client:
    def __init__(self, port, code, workspace):
        if not 0 < int(port) <= 65535 or not str(code).strip():
            raise ValueError("请核对本机端口、项目编号与配对码。")
        self.port = int(port)
        self.workspace = workspace
        self.token = None
        self.token = self.request("/api/pair", {"code": str(code).strip()})["token"]

    def request(self, path, body=None):
        payload = json.dumps(body).encode() if body is not None else None
        return self._send(path, payload, "application/json")

    def upload(self, name: str, data: bytes) -> dict:
        if not self.workspace:
            raise ValueError("请先选择一个项目。")
        path = "/api/v1/workspaces/" + quote(self.workspace, safe="") + "/materials?name=" + quote(name, safe="")
        return self._send(path, data, "application/octet-stream")

    def _send(self, path, payload, content_type):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        headers = {"Origin": "http://127.0.0.1" + (f":{self.port}" if self.port != 80 else ""),
                   "Content-Type": content_type}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        try:
            c.request("GET" if payload is None else "POST", path, payload, headers)
            res = c.getresponse()
            value = json.loads(res.read())
            if res.status not in (200, 201):
                raise ValueError(value.get("error", "目标操作未成功，请刷新状态。"))
            return value
        finally:
            c.close()

    def graph(self, current, run_id):
        study = self.request("/api/v1/research/runs/" + quote(run_id, safe=""))
        if (study.get("workspaceId") != self.workspace or study.get("goalId") != current["id"]
                or study.get("id") != run_id):
            raise ValueError("研究所属项目或目标已变更。")
        return study

    def manuscript(self, current, run_id, *, export=None, edition=None, action="research", request_id=None):
        path = "/api/v1/workspaces/" + quote(self.workspace, safe="") + "/desk"
        desk = self.request(path)
        run = next((r for r in desk["runs"] if r["id"] == run_id and r.get("goalId") == current["id"]), None)
        if run is None or run["status"] == "revoked":
            raise ValueError("此稿件不可用，请核对当前目标和材料授权。")
        versions = run.get("versions") or []
        chosen = edition if edition is not None else run.get("adopted")
        version = next((v for v in versions if v["number"] == chosen), None) if chosen is not None else (
            versions[-1] if versions else None)
        if chosen is not None and not version:
            raise ValueError("找不到所选稿件版本。")
        if action == "adopt":
            if not version or edition is None:
                raise ValueError("请选择要采用的版次。")
            result = self.request(path, {"revision": desk["revision"], "requestId": request_id,
                                         "action": "adopt", "runId": run_id, "version": edition})
            accepted = next((r for r in result["runs"] if r["id"] == run_id and
                             r.get("goalId") == current["id"]), None)
            if not accepted or accepted.get("adopted") != edition:
                raise ValueError("未收到所选稿件的采用记录，请刷新后核对。")
            return {"adopted": edition, "runId": run_id}
        if export is None:
            usage = run.get("usage")
            if run.get("driver") == "native" and run.get("nativeRunId") == run_id:
                usage = (self.graph(current, run_id).get("budget") or {}).get("usage")
            pending = version.get("pending") if version else None
            if pending is None and (not version or version == versions[-1]):
                pending = run.get("pending")
            item = {"id": run_id, "status": run["status"], "phase": run.get("phase"),
                    "number": version["number"] if version else None,
                    "adopted": bool(version and version["number"] == run.get("adopted")),
                    "incomplete": bool(version and version["number"] == 1 and
                                       run.get("incompleteFirst", run.get("partial"))),
                    "pending": pending or [], "usage": usage}
            if action == "research":
                item["body"] = version["body"] if version else run.get("workingText") or ""
            return {"manuscript": item}
        if not version:
            raise ValueError("当前研究尚无可导出的稿件。")
        archive = export == "sources"
        response = self.request(path + "/export", {"revision": desk["revision"], "runId": run_id,
                                                    "version": version["number"], "sourcePack": archive})
        # Only use a local filename. A paired server cannot choose a filesystem path.
        content = base64.b64decode(response["content"], validate=True)
        target = Path.cwd() / ("Misaka-" + secrets.token_hex(5) + (".zip" if archive else ".docx"))
        with target.open("xb") as output:
            output.write(content)
        return {"exported": str(target), "version": version["number"], "runId": run_id}

    def execute(self, words, *, gid=None, request_id=None, grant=None, reviewed=None):
        if not self.workspace:
            raise ValueError("请先选择一个项目。")
        action = words[0] if words else "show"
        if action in INTERACTIVE_COMMANDS:
            raise ValueError("项目和材料命令请使用 --interactive。若要创建同名目标，请在前面加 create。")
        rid = request_id or secrets.token_hex(16)
        if action not in ACTIONS:
            objective = " ".join(words[1:] if action == "create" else words).strip()
            if not objective:
                raise ValueError("请提供研究目标。")
            return self.request(API, {"workspaceId":self.workspace,"objective":objective,"requestId":rid})
        listing = self.request(API+"?workspaceId="+quote(self.workspace, safe=""))
        if action == "list":
            return listing
        current = next((g for g in listing["goals"] if g["id"] == (gid or listing["currentId"])), None)
        if current is None:
            raise ValueError("该项目没有对应目标。可先用 /goal 加研究问题创建目标。")
        if reviewed is not None and any(current[k] != reviewed[k] for k in
                                        ("id", "workspaceId", "version", "authVersion", "budgetSpent")):
            raise ValueError("确认期间目标或用量已更新，请重新核对授权。")
        if action == "show":
            return current
        if action in {"research", "adopt", "pending", "export", "graph"}:
            args = list(words[1:])
            export = None
            if action == "export":
                export = args.pop(0) if args and args[0] in {"word", "sources"} else "word"
            run_id, edition = _edition(args, current.get("runIds"), required=action == "adopt")
            if action == "graph":
                if edition is not None or (current.get("authScope") or {}).get("engine") != "native":
                    raise ValueError("用 /goal graph [研究编号] 查看原生研究图。")
                return {"research": self.graph(current, run_id)}
            return self.manuscript(current, run_id, export=export, edition=edition, action=action, request_id=rid)
        payload = {"requestId": rid, "action": action, "expectedAuthVersion":current["authVersion"],
                   "expectedVersion":current["version"]}
        if action == "edit":
            payload["objective"] = " ".join(words[1:])
        elif action == "verify":
            if len(words) == 4 and not (current.get("acceptance") or current.get("requiredAnswers")):
                payload.update(runId=words[1], edition=int(words[2]), item="", reason=words[3])
            elif len(words) == 5:
                payload.update(runId=words[1], edition=int(words[2]), item=words[3], reason=words[4])
            else:
                raise ValueError("请填写 verify 研究编号 版次 [验收项] 核验理由。")
        elif action == "confirm":
            if not isinstance(grant, dict) or set(grant) != {"authScope","budgetCap","closeoutReserve"}:
                raise ValueError("请明确提供 authScope、budgetCap、closeoutReserve 后确认授权。")
            payload.update(grant)
        elif len(words) > 1:
            raise ValueError("请用 --id 明确指定目标。")
        return self.request(API+"/"+quote(current["id"],safe="")+"/commands",payload)


def describe(value):
    from misaka.cli.chat import _display_value

    return _display_value(_describe(value))


def _describe_usage(usage):
    if not usage:
        return ""
    def number(name):
        return f"{usage[name]:,}" if usage.get(name) is not None else "未知"
    amounts = (f"已确认 {number('total')} tokens · 输入 {number('input')}（含缓存命中 {number('cacheRead')}）"
               f" · 输出 {number('output')}（含推理 {number('reasoning')}）")
    if usage.get("unknown"):
        amounts += f" · 用量未知 {number('unknown')} 次，暂留额度 {number('held')} tokens"
    if usage.get("inFlight"):
        amounts += f" · 在途 {number('inFlight')} 次"
    if usage.get("estimatedCostUsd") is not None:
        amounts += f" · 已确认部分估算费用 USD {usage['estimatedCostUsd']:.6g}"
    if usage.get("incomplete"):
        amounts += " · 记录不完整"
    return amounts


def _describe(value):
    if "adopted" in value:
        return f'作者已采用第 {value["adopted"]} 版，证据核实状态保持不变。'
    if "exported" in value:
        return f'已导出第 {value["version"]} 版 · {value["exported"]}'
    if "manuscript" in value:
        r = value["manuscript"]
        version = f'第 {r["number"]} 版' if r["number"] else "尚未交稿"
        if r.get("adopted"):
            version += " · 作者已采用"
        if r.get("incomplete"):
            version += " · 中断片段，请先保存完整稿件"
        if not r["number"] and r.get("body"):
            version = "工作稿预览，尚未交稿"
        pending = r.get("pending") or []
        lines = [version, _describe_usage(r.get("usage"))]
        if "body" in r:
            if pending:
                target = f' {r["number"]}' if r["number"] else ""
                lines.append(f'待核 {len(pending)} 项，查看 /goal pending {r["id"]}{target}')
            lines.append(r["body"] or r.get("phase") or "")
        else:
            lines.extend(pending or ["暂无待核事项。"])
        return "\n".join(filter(None, lines))
    if "research" in value:
        r = value["research"]
        lines = [f'{r["id"]} · {r["status"]} · {r["question"]}', _describe_usage((r.get("budget") or {}).get("usage"))]
        for node in r["nodes"]:
            lines.append(f'{node["id"]} · {node["status"]} · {node["question"]}')
            for plan in node.get("plans", []):
                lines.append(f'第 {plan["round"]} 轮计划\n{plan["text"]}')
            for card in node["cards"]:
                lines.append(f'{card["id"]} · {card.get("assignee")} · {card["status"]} · {card["title"]}')
        for issue in r.get("memberObjections", []):
            lines.extend([f'{issue["by"]} · {issue["claim"]}', issue["evidence"],
                          issue.get("disposition") or "待处置", issue.get("reason") or "",
                          issue.get("correction") or "", *issue.get("executedTaskIds", []),
                          *issue.get("branchNodeIds", [])])
        lines.append(r.get("report") or r.get("waitingReason") or r.get("phase", ""))
        return "\n".join(filter(None, lines))
    if "goals" in value:
        return "\n".join(describe(g) for g in value["goals"]) or "本项目暂无目标。"
    scope = value.get("authScope") or {}
    engine = ("原生研究规划" if scope.get("engine") == "native" else "共读分工") if scope else "待授权"
    first = len(scope.get("memberFirstSourceIds", []))
    state = value.get("blocker") or value.get("endReason") or value.get("nextStep") or ""
    if state == "awaiting_verification":
        field = " 验收项" if value.get("acceptance") or value.get("requiredAnswers") else ""
        state = f"等待作者核验。请在工作台核对原文，再用 /goal verify 研究编号 版次{field} 核验理由。"
    return (f'{value["id"]} · {value["status"]} · {value["objective"]}\n'
            f'{engine} · 成员先查阅 {first} 份材料\n'
            f'调用 {value["budgetSpent"]}/{value["budgetCap"]}，收尾预留 {value["closeoutReserve"]}，'
            f'未知回执 {value["unknownReceipts"]}\n'
            f'{state}\n'
            f'研究 {", ".join(value["runIds"]) or "尚未启动"}')


def _default_port() -> int | None:
    raw = os.environ.get("MISAKA_DESK_PORT", "").strip()
    if not raw:
        return None
    try:
        port = int(raw)
    except ValueError:
        return None
    return port if 0 < port <= 65535 else None


def _wants_paired_mode(argv: list[str]) -> bool:
    paired_flags = {"--port", "--workspace", "--interactive", "--grant", "--request-id"}
    for token in argv:
        if token in paired_flags or any(token.startswith(f + "=") for f in paired_flags):
            return True
    return _default_port() is not None


def run(argv):
    if not _wants_paired_mode(argv) and "-h" not in argv and "--help" not in argv:
        from misaka.cli import goal_local

        return goal_local.run(argv)
    p = argparse.ArgumentParser(prog="misaka goal",description="连接已运行的本机工作台（不传 --port 时默认在当前项目本地直跑，无需配对码）。配对码只从标准输入读取。")
    p.add_argument("--port",type=int,default=_default_port(),help="本机工作台端口（也可通过环境变量 MISAKA_DESK_PORT 指定）。")
    p.add_argument("--workspace", help="项目编号。交互模式中可从列表选择或新建。")
    p.add_argument("--interactive", action="store_true", help="一次配对，连续管理项目、材料、目标及稿件。")
    p.add_argument("--id")
    p.add_argument("--grant",type=Path,help="确认用授权 JSON。原生规划在 authScope 中指定 engine=native，可指定 memberFirstSourceIds。请勿填写凭据。")
    p.add_argument("--request-id")
    p.add_argument("--json",action="store_true")
    p.add_argument("words",nargs="*",help="目标文本，或 list/show/graph [研究编号]、research/pending [研究编号] [版次]、adopt [研究编号] 版次、export [word|sources] [研究编号] [版次]、edit/confirm [native|basic|closeout]/pause/resume/stop/clear/revoke/verify")
    args = p.parse_args(argv)
    if args.port is None:
        p.error("请指定 --port（或设置环境变量 MISAKA_DESK_PORT）以连接已运行的本机工作台。")
    if args.words and args.words[0] in INTERACTIVE_COMMANDS:
        p.error("项目和材料命令请使用 --interactive，文件路径请在提示时输入。")
    if not args.interactive and not args.workspace:
        p.error("请指定 --workspace 或使用 --interactive 选择项目。")
    if args.interactive and (args.words or args.id or args.grant or args.json or args.request_id):
        p.error("交互模式只需要端口和可选的项目编号。")
    try:
        code = getpass.getpass("本机配对码：") if sys.stdin.isatty() else sys.stdin.readline()
        client = Client(args.port,code,args.workspace)
        if args.interactive:
            from misaka.cli.goal_prompt import interactive

            return asyncio.run(interactive(client))
        grant = json.loads(args.grant.read_text(encoding="utf-8-sig")) if args.grant else None
        rid = args.request_id or secrets.token_hex(16)
        if args.words and args.words[0] not in READ_ACTIONS:
            print("请求编号",rid,file=sys.stderr,flush=True)
        if args.words[:1] == ["confirm"] and grant is None and sys.stdin.isatty():
            from misaka.cli.goal_prompt import Terminal, confirm

            mode = _confirm_mode(args.words)
            result = asyncio.run(confirm(client, Terminal(), gid=args.id, request_id=rid, **mode))
            if result is None:
                return 1
        else:
            if args.words[:1] == ["confirm"] and len(args.words) > 1:
                raise ValueError("脚本授权请使用 confirm --grant，并在授权文件中明确选择研究方式。")
            result = client.execute(args.words,gid=args.id,request_id=rid,grant=grant)
        print(json.dumps(result,ensure_ascii=False) if args.json else describe(result))
        return 0
    except (EOFError, ValueError, OSError, KeyError, http.client.HTTPException) as exc:
        print("目标操作未确认，请核对原请求。",str(exc),file=sys.stderr)
        return 1


def _confirm_mode(words):
    if len(words) == 1:
        return {}
    if len(words) != 2 or words[1] not in CONFIRM_MODES:
        raise ValueError("使用 confirm、confirm native、confirm basic 或 confirm closeout。")
    return CONFIRM_MODES[words[1]]


def slash(client=None, *, local_handler=None):
    """Local-first /goal slash command; opt into paired desktop mode via `/goal connect`."""

    async def command(raw, ctx):
        nonlocal client
        try:
            # Free text can contain apostrophes, quotes, line breaks and Windows paths.
            first = raw.split(maxsplit=1)[:1]
            if first and first[0] not in ACTIONS | INTERACTIVE_COMMANDS | {"create", "local", "status"}:
                words = [raw.strip()]
            elif first and first[0] in {"create", "edit"}:
                words = raw.split(maxsplit=1)
            else:
                words = shlex.split(raw)
            if words[:1] == ["local"]:
                local_raw = " ".join(words[1:])
                if local_handler is not None:
                    await local_handler(local_raw, ctx)
                else:
                    from misaka.cli import goal_local

                    summary = await asyncio.to_thread(goal_local.execute_slash, local_raw)
                    ctx.ui.notify(summary, "info")
                return
            if client is None and words[:1] != ["connect"]:
                if local_handler is not None:
                    await local_handler(raw, ctx)
                else:
                    from misaka.cli import goal_local

                    summary = await asyncio.to_thread(goal_local.execute_slash, raw)
                    ctx.ui.notify(summary, "info")
                return
            if client is None or words[:1] == ["connect"]:
                port = await ctx.ui.input("本机工作台端口")
                if not port:
                    return
                wid = await ctx.ui.input("工作台项目编号，留空从列表选择")
                if wid is None:
                    return
                code = await ctx.ui.input("一次性配对码")
                if not code:
                    return
                paired = await asyncio.to_thread(Client, port, code, wid.strip())
                if not paired.workspace:
                    from misaka.cli.goal_prompt import choose_project

                    if not await choose_project(paired, ctx.ui):
                        return
                client = paired
                if words[:1] == ["connect"]:
                    ctx.ui.notify("已连接本机工作台。","info")
                    return
            if words[:1] == ["project"]:
                from misaka.cli.goal_prompt import choose_project

                if await choose_project(client, ctx.ui):
                    ctx.ui.notify("已连接项目 " + client.workspace, "info")
                return
            if words[:1] == ["materials"]:
                from misaka.cli.goal_materials import manage

                message = await manage(client, ctx.ui, words[1:])
                if message:
                    ctx.ui.notify(message, "info")
                return
            if words[:1] == ["confirm"]:
                if words[1:] == ["json"]:
                    reviewed = await asyncio.to_thread(client.execute, ["show"])
                    raw_scope = await ctx.ui.editor("确认授权范围、预算与收尾预留", "{}")
                    if not raw_scope:
                        return
                    value = await asyncio.to_thread(client.execute, ["confirm"], grant=json.loads(raw_scope),
                                                    reviewed=reviewed)
                else:
                    from misaka.cli.goal_prompt import confirm

                    value = await confirm(client, ctx.ui, **_confirm_mode(words))
                    if value is None:
                        return
            else:
                value = await asyncio.to_thread(client.execute, words)
            ctx.ui.notify(describe(value),"info")
        except (ValueError, OSError, KeyError, http.client.HTTPException) as exc:
            ctx.ui.notify("目标操作未确认。"+str(exc),"error")
    return command
