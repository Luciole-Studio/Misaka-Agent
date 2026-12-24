"""Local standalone /goal runner (no desktop HTTP port or pairing code required)."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import os
import sqlite3
import sys
import time
from pathlib import Path

from misaka.core import goal, goal_rounds
from misaka.core.platform import tasks

_LOG = logging.getLogger(__name__)

LOCAL_ACTIONS = frozenset({"list", "show", "status", "pause", "resume", "stop"})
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
    except (ImportError, OSError, ValueError, TypeError):
        _LOG.debug("Failed to read default model from config", exc_info=True)
    return "default"


def _discover_materials(project_dir: Path) -> list[dict]:
    """Build scope materials from indexed local documents, or fallback to workspace scope."""
    materials: list[dict] = []
    try:
        from misaka.core.documents import index as corpus

        list_docs = getattr(corpus, "list_documents", None)
        docs = list_docs(str(project_dir)) if callable(list_docs) else ()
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
    except (ImportError, OSError, sqlite3.Error, ValueError, TypeError):
        _LOG.debug("Failed to discover local indexed materials", exc_info=True)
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


def _bind_run_safely(con, goal_id: str, run_id: str, project_dir: Path, fallback: dict) -> dict:
    try:
        if hasattr(goal, "bind_research_run"):
            return goal.bind_research_run(con, goal_id, run_id, root=project_dir)
    except (ValueError, goal.GoalConflict):
        pass
    ids = list(fallback.get("runIds") or ())
    if run_id not in ids:
        ids.append(run_id)
    with tasks.write_txn(con):
        con.execute("UPDATE goal_runs SET run_ids_json=? WHERE id=?", (json.dumps(ids), goal_id))
    return goal.get_goal(con, goal_id, root=project_dir) or {**fallback, "runIds": ids}


def sync_goal_from_research(
    con: sqlite3.Connection,
    goal_id: str,
    run_id: str,
    *,
    root: Path,
    calls_delta: int = 0,
    next_step: str | None = None,
    finished_result: dict | None = None,
) -> dict | None:
    """Keep local `.misaka/goals.db` budgetSpent, nextStep, and terminal summary in sync with ResearchWorkflow."""
    row = con.execute(
        "SELECT id, status, version, budget_cap, budget_spent, next_step FROM goal_runs WHERE id=?",
        (goal_id,),
    ).fetchone()
    if row is None:
        return None
    now = int(time.time())
    budget_cap = int(row["budget_cap"] or 0)
    spent = int(row["budget_spent"] or 0)
    if calls_delta > 0:
        spent = min(budget_cap, spent + int(calls_delta)) if budget_cap > 0 else spent + int(calls_delta)
    step = (next_step or "").strip() or row["next_step"] or ""
    old_status = row["status"]
    status = old_status
    end_reason = None
    blocker = None
    if isinstance(finished_result, dict):
        reason = str(finished_result.get("reason") or "").strip().lower()
        final = finished_result.get("final")
        final_path = str(final.get("path") or "").strip() if isinstance(final, dict) else ""
        if reason in {"done", "completed"}:
            spent = max(spent, 1)
            step = f"已完成终稿：{final_path}" if final_path else "研究已完成"
            if old_status == "running":
                status = "achieved"
                end_reason = "completed"
        elif reason in {"stopped", "user_stopped"}:
            if final_path:
                step = f"已停止（阶段稿：{final_path}）"
            if old_status == "running":
                status = "stopped"
                end_reason = "user_stopped"
        elif reason == "waiting_input":
            step = "等待作者澄清或确认"
            if old_status == "running":
                status = "paused"
        elif reason == "failed":
            step = f"研究异常中断（{final_path}）" if final_path else "研究异常中断，可用 /goal resume 恢复"
            if old_status == "running":
                status = "blocked"
                blocker = "research_failed"
    next_version = int(row["version"] or 1) + (1 if status != old_status else 0)
    with tasks.write_txn(con):
        con.execute(
            """UPDATE goal_runs
               SET budget_spent=?, next_step=?, status=?, version=?,
                   end_reason=COALESCE(?, end_reason),
                   blocker=COALESCE(?, blocker),
                   last_progress_at=?, updated_at=?
               WHERE id=?""",
            (spent, step, status, next_version, end_reason, blocker, now, now, goal_id),
        )
    return goal.get_goal(con, goal_id, root=root)


def _print_progress(event: dict) -> None:
    msg = str(event.get("message") or "").strip()
    if msg:
        print(msg, flush=True)
    for item in event.get("tasks") or []:
        title = item.get("title") or ""
        assignee = item.get("assignee") or ""
        if title:
            print(f"  - {title} → Sister {assignee}", flush=True)


def _launch_local_research(
    project_dir: Path,
    objective: str,
    *,
    mode: str,
    budget_cap: int,
    con: sqlite3.Connection | None = None,
    goal_id: str | None = None,
    resume_run_id: str | None = None,
) -> str | None:
    """Start or resume a real local ResearchWorkflow run with scoped auto-approval."""
    from misaka.config import current_config
    from misaka.core.platform import budget
    from misaka.core.platform import cards as card_files
    from misaka.core.research import modes, runs, workflow
    from misaka.core.research import node as research_node
    from misaka.utils import loop_watchdog

    cfg = dict(current_config() or {})
    own_con = con is None
    db_con = con if con is not None else connect(project_dir)
    try:
        runs.init(db_con)
        if resume_run_id:
            run_id = str(resume_run_id)
            print(f"正在恢复本地研究 {run_id}（{project_dir}）…", flush=True)
        else:
            limits = modes.for_start(
                {"mode": mode, "plan_approval": False, "max_calls": budget_cap},
                cfg,
            )
            card_files.init_project(str(project_dir), draft_brief=False, git=False)
            run = runs.create(
                db_con,
                workspace=str(project_dir),
                question=objective,
                limits=limits,
                token_start=budget.spent(db_con),
            )
            run_id = str(run["id"])
            if goal_id:
                try:
                    goal.bind_research_run(db_con, goal_id, run_id, root=project_dir)
                except (ValueError, goal.GoalConflict):
                    pass
            print(
                f"已启动持续目标研究 {run_id} | {project_dir} | 模式 {modes.mode(run)}（范围内自动执行，Ctrl+C 可安全暂停）",
                flush=True,
            )

        def _on_progress(event: dict) -> None:
            _print_progress(event)
            if goal_id and isinstance(event, dict):
                step_msg = str(event.get("message") or "").strip()
                task_count = len(event.get("tasks") or ())
                delta = task_count if task_count > 0 else (1 if step_msg else 0)
                try:
                    sync_goal_from_research(
                        db_con,
                        goal_id,
                        run_id,
                        root=project_dir,
                        calls_delta=delta,
                        next_step=step_msg or None,
                    )
                except (OSError, sqlite3.Error, ValueError):
                    pass

        loop_watchdog.configure("research", exit_on_stall=False)
        try:
            out = asyncio.run(
                loop_watchdog.watched(
                    workflow.run(
                        db_con,
                        cfg,
                        research_node.ProcessSpawner(show_output=True),
                        run_id=run_id,
                        poll_seconds=1.0,
                        resume=bool(resume_run_id),
                        progress=_on_progress,
                    )
                )
            )
        except KeyboardInterrupt:
            runs.request_stop(db_con, run_id)
            if goal_id:
                try:
                    goal.pause_goal(db_con, goal_id, root=project_dir, reason="user_paused")
                except (ValueError, goal.GoalConflict):
                    pass
            print(f"\n已安全暂停目标研究 {run_id}。随时可运行 `misaka goal resume` 续跑。", flush=True)
            return run_id

        if goal_id and isinstance(out, dict):
            try:
                sync_goal_from_research(db_con, goal_id, run_id, root=project_dir, finished_result=out)
            except (OSError, sqlite3.Error, ValueError):
                pass

        reason = out.get("reason") if isinstance(out, dict) else ""
        if reason:
            print(f"研究 {run_id}：{reason}", flush=True)
        final = out.get("final") if isinstance(out, dict) else None
        if isinstance(final, dict) and final.get("path"):
            print(final["path"], flush=True)
        return run_id
    finally:
        if own_con:
            db_con.close()


def create_and_confirm_local_goal(
    con: sqlite3.Connection,
    project_dir: Path,
    objective: str,
    *,
    mode: str = "standard",
    budget_cap: int = DEFAULT_BUDGET,
    closeout_reserve: int = DEFAULT_RESERVE,
) -> dict:
    """Create and authorize a local goal in one step (no pairing code required)."""
    wid = _workspace_id(project_dir)
    scope = _build_local_scope(project_dir, mode=mode)
    created = goal.create_goal(
        con,
        wid,
        objective,
        root=project_dir,
        auth_scope=scope,
        budget_cap=budget_cap,
        closeout_reserve=closeout_reserve,
        bind=True,
    )
    return goal.confirm_authorization(
        con,
        created["id"],
        root=project_dir,
        expected_version=created["authVersion"],
        auth_scope=scope,
        budget_cap=budget_cap,
        closeout_reserve=closeout_reserve,
    )


def run(argv: list[str], *, project_dir: Path | None = None, launcher=None) -> int:
    p = argparse.ArgumentParser(
        prog="misaka goal",
        description="在当前项目目录直接创建并推进持续研究目标（零配对码、零二次确认；传入 --port 可连本机桌面工作台）。",
    )
    p.add_argument("--mode", choices=("standard", "deep"), default="standard", help="研究模式（默认 standard）")
    p.add_argument("--budget", type=int, default=DEFAULT_BUDGET, help=f"调用预算上限（默认 {DEFAULT_BUDGET}）")
    p.add_argument("--reserve", type=int, default=DEFAULT_RESERVE, help=f"收尾预留调用次数（默认 {DEFAULT_RESERVE}）")
    p.add_argument("--id", help="目标编号（缺省时使用当前绑定目标）")
    p.add_argument("--yes", "-y", action="store_true", help="兼容参数（现已默认零确认直接开始）")
    p.add_argument("--no-run", action="store_true", help="仅完成本地立项与授权，不立即启动研究进程")
    p.add_argument("--json", action="store_true", help="以 JSON 格式输出结果")
    p.add_argument("words", nargs="*", help="目标文本，或 list / status / show / pause / resume / stop [目标编号]")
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
            if cmd in {"show", "status"}:
                result = target
            elif cmd == "pause":
                result = goal.pause_goal(con, target["id"], root=root, reason="user_paused")
            elif cmd == "resume":
                result = goal.resume_goal(con, target["id"], root=root)
                run_ids = result.get("runIds") or []
                if not args.no_run and run_ids:
                    if launcher is not None:
                        launcher(root, result["objective"], mode=(result.get("authScope") or {}).get("mode", args.mode), budget_cap=result["budgetCap"])
                    else:
                        _launch_local_research(
                            root,
                            result["objective"],
                            mode=(result.get("authScope") or {}).get("mode", args.mode),
                            budget_cap=result["budgetCap"],
                            con=con,
                            goal_id=result["id"],
                            resume_run_id=run_ids[-1],
                        )
                        refreshed = goal.get_goal(con, result["id"], root=root)
                        if refreshed is not None:
                            result = refreshed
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

        confirmed = create_and_confirm_local_goal(
            con,
            root,
            objective,
            mode=args.mode,
            budget_cap=args.budget,
            closeout_reserve=args.reserve,
        )

        if not args.no_run:
            if launcher is not None:
                run_id = launcher(root, objective, mode=args.mode, budget_cap=args.budget)
                if run_id:
                    confirmed = _bind_run_safely(con, confirmed["id"], str(run_id), root, confirmed)
            else:
                run_id = _launch_local_research(
                    root,
                    objective,
                    mode=args.mode,
                    budget_cap=args.budget,
                    con=con,
                    goal_id=confirmed["id"],
                )
                if run_id:
                    refreshed = goal.get_goal(con, confirmed["id"], root=root)
                    confirmed = refreshed if refreshed is not None else _bind_run_safely(con, confirmed["id"], run_id, root, confirmed)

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
            if cmd in {"show", "status"}:
                return _describe_local(target)
            if cmd == "pause":
                return _describe_local(goal.pause_goal(con, target["id"], root=root, reason="user_paused"))
            if cmd == "resume":
                return _describe_local(goal.resume_goal(con, target["id"], root=root))
            if cmd == "stop":
                return _describe_local(goal.stop_goal(con, target["id"], root=root, reason="user_stopped"))
        confirmed = create_and_confirm_local_goal(
            con,
            root,
            text,
            mode="standard",
            budget_cap=DEFAULT_BUDGET,
            closeout_reserve=DEFAULT_RESERVE,
        )
        if launcher is not None:
            run_id = launcher(root, text, mode="standard", budget_cap=DEFAULT_BUDGET)
            if run_id:
                confirmed = _bind_run_safely(con, confirmed["id"], str(run_id), root, confirmed)
        return _describe_local(confirmed)
    finally:
        con.close()
