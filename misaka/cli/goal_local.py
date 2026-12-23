"""Local standalone /goal runner (no desktop HTTP port or pairing code required)."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sqlite3
import sys
from pathlib import Path

from misaka.core import goal, goal_rounds
from misaka.core.platform import tasks

LOCAL_ACTIONS = frozenset({"list", "show", "pause", "resume", "stop"})
DEFAULT_BUDGET = 10
DEFAULT_RESERVE = 2


def _db_path(project_dir: Path) -> Path:
    path = project_dir / ".misaka" / "goals.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def connect(project_dir: Path) -> sqlite3.Connection:
    con = tasks.connect(str(_db_path(project_dir)))
    goal.init(con)
    goal_rounds.init(con)
    return con


def _workspace_id(project_dir: Path) -> str:
    resolved = str(project_dir.resolve())
    return "local_" + hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:12]


def _default_model() -> str:
    try:
        from misaka.config import current_config

        cfg = current_config() or {}
        model = str(cfg.get("model") or cfg.get("default_model") or "").strip()
        if model:
            return model
    except Exception:
        pass
    return "default"


def _discover_materials(project_dir: Path) -> list[dict]:
    """Build scope materials from indexed local documents, or fallback to workspace scope."""
    materials: list[dict] = []
    try:
        from misaka.core.documents import index as corpus

        docs = corpus.list_documents(str(project_dir))
        for doc in docs or ():
            doc_id = str(doc.get("id") or doc.get("doc_id") or "").strip()
            pages = int(doc.get("pages") or doc.get("page_count") or 1)
            ver = str(doc.get("sha256") or doc.get("version") or "local").strip()[:16] or "local"
            if doc_id:
                materials.append({
                    "sourceId": doc_id,
                    "sourceVersion": ver,
                    "ranges": [{"first": 1, "last": max(1, pages)}],
                })
    except Exception:
        pass
    if not materials:
        materials.append({
            "sourceId": "workspace",
            "sourceVersion": "local",
            "ranges": [{"first": 1, "last": 1}],
        })
    return materials


def _build_local_scope(project_dir: Path, *, mode: str, model: str | None = None) -> dict:
    chosen_model = (model or "").strip() or _default_model()
    return {
        "models": [chosen_model],
        "model": chosen_model,
        "tools": ["read"],
        "mode": mode,
        "members": [],
        "allowSupplement": True,
        "allowCloseout": False,
        "materials": _discover_materials(project_dir),
    }


def _describe_local(value: dict) -> str:
    if "goals" in value:
        items = value["goals"]
        if not items:
            return "当前项目暂无本地目标。"
        lines = []
        for g in items:
            tag = " [当前]" if g.get("bound") else ""
            lines.append(
                f'{g["id"]}{tag} · {g["status"]} · {g["objective"]} '
                f'(调用 {g["budgetSpent"]}/{g["budgetCap"]})'
            )
        return "\n".join(lines)
    scope = value.get("authScope") or {}
    mode = scope.get("mode", "standard")
    runs = ", ".join(value.get("runIds") or ()) or "尚未启动"
    state = value.get("blocker") or value.get("endReason") or value.get("nextStep") or ""
    lines = [
        f'{value["id"]} · {value["status"]} · {value["objective"]}',
        f'模式：{mode}（范围内自动执行） · 预算：{value["budgetSpent"]}/{value["budgetCap"]}（收尾预留 {value["closeoutReserve"]}）',
        f'关联研究：{runs}',
    ]
    if state:
        lines.append(f'状态说明：{state}')
    return "\n".join(lines)


def _resolve_target(con, project_dir: Path, wid: str, gid: str | None) -> dict:
    item = goal.get_goal(con, gid, root=project_dir) if gid else goal.current_goal(con, wid, root=project_dir)
    if item is None:
        raise ValueError("当前项目没有匹配的目标，请先输入目标文本创建。")
    return item


def _launch_local_research(project_dir: Path, objective: str, *, mode: str, budget_cap: int) -> str | None:
    """Start local research workflow with plan_approval=False (within-scope auto execution)."""
    from misaka.core.research import modes, workflow

    limits = modes.for_start(
        {"mode": mode, "plan_approval": False, "max_calls": budget_cap},
        {},
    )
    run_id = asyncio.run(workflow.run(objective, cwd=str(project_dir), limits=limits))
    return str(run_id) if run_id else None


def run(argv: list[str], *, project_dir: Path | None = None, launcher=None) -> int:
    p = argparse.ArgumentParser(
        prog="misaka goal",
        description="在当前项目目录直接创建并推进持续研究目标（无需端口与配对码；传入 --port 可连本机桌面工作台）。",
    )
    p.add_argument("--mode", choices=("standard", "deep"), default="standard", help="研究模式（默认 standard）")
    p.add_argument("--budget", type=int, default=DEFAULT_BUDGET, help=f"调用预算上限（默认 {DEFAULT_BUDGET}）")
    p.add_argument("--reserve", type=int, default=DEFAULT_RESERVE, help=f"收尾预留调用次数（默认 {DEFAULT_RESERVE}）")
    p.add_argument("--id", help="目标编号（缺省时使用当前绑定目标）")
    p.add_argument("--yes", "-y", action="store_true", help="跳过交互确认直接授权并开始")
    p.add_argument("--no-run", action="store_true", help="仅完成本地立项与授权，不立即启动研究进程")
    p.add_argument("--json", action="store_true", help="以 JSON 格式输出结果")
    p.add_argument("words", nargs="*", help="目标文本，或 list / show / pause / resume / stop [目标编号]")
    args = p.parse_args(argv)

    root = (project_dir or Path(os.getcwd())).resolve()
    wid = _workspace_id(root)
    con = connect(root)
    try:
        words = list(args.words)
        if not words or words[0] == "list":
            result = goal.list_goals(con, wid, root=root)
            print(json.dumps(result, ensure_ascii=False) if args.json else _describe_local(result))
            return 0

        cmd = words[0]
        if cmd in LOCAL_ACTIONS:
            gid = args.id or (words[1] if len(words) > 1 else None)
            target = _resolve_target(con, root, wid, gid)
            if cmd == "show":
                result = target
            elif cmd == "pause":
                result = goal.pause_goal(con, target["id"], root=root, reason="user_paused")
            elif cmd == "resume":
                result = goal.resume_goal(con, target["id"], root=root)
            elif cmd == "stop":
                result = goal.stop_goal(con, target["id"], root=root, reason="user_stopped")
            else:
                result = target
            print(json.dumps(result, ensure_ascii=False) if args.json else _describe_local(result))
            return 0

        objective = " ".join(words).strip()
        if not objective:
            raise ValueError("请输入目标内容。")
        if args.budget <= args.reserve:
            raise ValueError("预算上限必须大于收尾预留次数。")

        scope = _build_local_scope(root, mode=args.mode)
        if not args.yes and sys.stdin.isatty():
            mat_count = len(scope["materials"])
            print(
                f"目标：{objective}\n"
                f"目录：{root}\n"
                f"策略：{args.mode} · 范围内自动执行（仅改题/扩材/加预算/外发询问） · 材料 {mat_count} 项 · 预算 {args.budget}（预留 {args.reserve}）"
            )
            answer = input("按回车确认并开始（输入 n 取消）：").strip().lower()
            if answer in {"n", "no", "cancel", "q"}:
                print("已取消。")
                return 0

        created = goal.create_goal(
            con,
            wid,
            objective,
            root=root,
            auth_scope=scope,
            budget_cap=args.budget,
            closeout_reserve=args.reserve,
            bind=True,
        )
        confirmed = goal.confirm_authorization(
            con,
            created["id"],
            root=root,
            expected_version=created["authVersion"],
            auth_scope=scope,
            budget_cap=args.budget,
            closeout_reserve=args.reserve,
        )

        if not args.no_run:
            launch = launcher or _launch_local_research
            run_id = launch(root, objective, mode=args.mode, budget_cap=args.budget)
            if run_id:
                try:
                    confirmed = goal.bind_research_run(con, confirmed["id"], run_id, root=root)
                except (ValueError, goal.GoalConflict):
                    confirmed = {**confirmed, "runIds": [*confirmed.get("runIds", ()), run_id]}

        print(json.dumps(confirmed, ensure_ascii=False) if args.json else _describe_local(confirmed))
        return 0
    except (EOFError, ValueError, OSError, goal.GoalConflict) as exc:
        print("本地目标操作未完成：", str(exc), file=sys.stderr)
        return 1
    finally:
        con.close()


def execute_slash(raw: str, *, project_dir: Path | None = None, launcher=None) -> str:
    """Handle in-session /goal commands locally without asking for desktop port/code."""
    root = (project_dir or Path(os.getcwd())).resolve()
    wid = _workspace_id(root)
    text = str(raw or "").strip()
    parts = text.split()
    con = connect(root)
    try:
        if not parts or parts[0] == "list":
            return _describe_local(goal.list_goals(con, wid, root=root))
        cmd = parts[0]
        if cmd in LOCAL_ACTIONS:
            gid = parts[1] if len(parts) > 1 else None
            target = _resolve_target(con, root, wid, gid)
            if cmd == "show":
                return _describe_local(target)
            if cmd == "pause":
                return _describe_local(goal.pause_goal(con, target["id"], root=root, reason="user_paused"))
            if cmd == "resume":
                return _describe_local(goal.resume_goal(con, target["id"], root=root))
            if cmd == "stop":
                return _describe_local(goal.stop_goal(con, target["id"], root=root, reason="user_stopped"))
        scope = _build_local_scope(root, mode="standard")
        created = goal.create_goal(
            con, wid, text, root=root, auth_scope=scope,
            budget_cap=DEFAULT_BUDGET, closeout_reserve=DEFAULT_RESERVE, bind=True,
        )
        confirmed = goal.confirm_authorization(
            con, created["id"], root=root, expected_version=created["authVersion"],
            auth_scope=scope, budget_cap=DEFAULT_BUDGET, closeout_reserve=DEFAULT_RESERVE,
        )
        if launcher is not None:
            run_id = launcher(root, text, mode="standard", budget_cap=DEFAULT_BUDGET)
            if run_id:
                confirmed = goal.bind_research_run(con, confirmed["id"], run_id, root=root)
        return _describe_local(confirmed)
    finally:
        con.close()
