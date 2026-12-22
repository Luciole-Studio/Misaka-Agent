"""Explicit control of one run. Re-check ownership again in the native driver."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from sqlite3 import Connection

from starlette.exceptions import HTTPException

from misaka.core.research import recovery, runs
from misaka.core.research.window import reserve_saved_root


@dataclass(frozen=True)
class RunCommand:
    con: Connection
    run: dict
    action: str
    request_id: str
    launch: Callable[..., Awaitable[None]]
    running: bool = False
    text: str = ""


async def recoverable(con, run):
    try:
        check = await recovery.verify_takeover(con, run["id"])
        if not check.ok:
            return False
        async with reserve_saved_root(con, run, run["root_session"], None, resume=True, adopt_here=False):
            return True
    except (OSError, ValueError, RuntimeError):
        return False


async def control_run(command: RunCommand):
    con, run = command.con, command.run
    if command.action == "stop":
        if run["status"] not in runs.ACTIVE:
            raise HTTPException(409, "这项研究已经结束。")
        try:
            with runs.owned_txn(con, run, allow_stop=True):
                if runs.get(con, run["id"])["status"] not in runs.ACTIVE:
                    raise HTTPException(409, "这项研究已经结束。")
                runs.request_stop(con, run["id"])
        except ValueError:
            raise HTTPException(409, "研究执行者已变动，请刷新核对。") from None
        # A driverless run may need native settlement to finish the stop.
        if not command.running and await recoverable(con, run):
            await command.launch(resume=False, text="")
    elif command.action == "resume":
        if (command.running or run["status"] in {"stopping", "done", "revoked"}
                or not await recoverable(con, run)):
            raise HTTPException(409, "研究已撤权或仍有执行者，尚未确认其已退出，请刷新后重试。")
        if run["status"] == "waiting_input" and not command.text.strip():
            raise HTTPException(400, "请先回答研究中的问题。")
        await command.launch(resume=True, text=command.text.strip())
    else:
        raise HTTPException(400, "未知的研究操作。")
    return {"requestId": command.request_id, "status": "accepted"}
