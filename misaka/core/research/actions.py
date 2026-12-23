"""Shared persistent research entry point. Scheduling still belongs to workflow.run."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from sqlite3 import Connection

from misaka.core.platform import budget, cards, tasks
from misaka.core.research import runs


@dataclass(frozen=True)
class ResearchSpec:
    con: Connection
    workspace: str
    question: str
    limits: dict
    origin_session: str | None = None
    from_run: str | None = None


async def start_research(spec: ResearchSpec, *, register: Callable[[dict], None] | None = None) -> dict:
    """Commit the initial graph and any caller's durable run binding together."""
    await asyncio.to_thread(cards.init_project, spec.workspace, draft_brief=False, git=False)
    runs.init(spec.con)
    with tasks.write_txn(spec.con):
        run = runs.create(
            spec.con, workspace=spec.workspace, question=spec.question, limits=spec.limits,
            token_start=budget.spent(spec.con), origin_session=spec.origin_session,
            **({"from_run": spec.from_run} if spec.from_run else {}),
        )
        if register:
            register(run)
        return run
