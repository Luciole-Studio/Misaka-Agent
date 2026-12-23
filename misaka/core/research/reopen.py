"""One-use panel reopen intents. Explicit /research resume retains its separate semantics."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import secrets
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass

from misaka.config import CFG, home
from misaka.core.messages import convertToLlm
from misaka.core.platform import budget, metering, tasks
from misaka.core.research import recovery, runs, views
from misaka.core.session_manager import readSessionHeader
from misaka.core.virtual_models import answersAsOtherModels

_LOG = logging.getLogger(__name__)
_OPEN = "research_reopen_requested"
_USED = "research_reopen_consumed"
_UNCAPPED = "research_reopen_uncapped"
_MAX_AGE = 120


@dataclass(frozen=True)
class Grant:
    run_id: str
    revision: str
    cap: int
    need: int
    request_key: tuple


def _event(con, rid, kind, value):
    con.execute("INSERT INTO events(task_id,kind,run_id,created_at,payload) VALUES(?,?,?,?,?)",
                (rid, kind, rid, int(time.time()), json.dumps(value)))


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _revision(con, rid, sid, path):
    """The approval, ownership and progress that were visible at the time of the click."""
    run = runs.get(con, rid)
    if (not sid or not path or not run or run["status"] != "active" or run["phase"] == "created"
            or not run["driver_lock"] or run["stop_requested"] or run["last_error"]
            or run["origin_session"] != sid or not recovery._same_path(path, run["root_session"])):
        return None
    matches = [r["id"] for r in runs.for_session(con, sid) if r["status"] != "done"]
    if matches != [rid]:
        return None
    root = runs.root(con, rid)
    if not recovery._same_path(root["session_file"], path):
        return None

    # CLI-only boards predate the desktop ledger. A managed run additionally
    # needs a finite call allowance and no unresolved send on any worker.
    from misaka.core.research.scope import managed_reopen_balance
    balance = managed_reopen_balance(con, rid)
    if balance is None:
        return None

    approvals = []
    for node in runs.nodes(con, rid):
        if node["status"] in {"failed", "waiting_input", "awaiting_approval"} or node["last_error"]:
            return None
        if not runs.is_root(node) and node["status"] in runs.NODE_TERMINAL:
            continue
        nid = node["id"]
        current = runs.current_plan(con, rid, nid)
        number, plan = current
        if (not plan or plan["payload"].get("status") != "ready" or not plan["tool_call_id"]
                or not runs.plan_started(con, rid, nid, current=current)):
            return None
        decision = runs.action(con, rid, nid, runs.start_key(number))
        approvals.append((nid, number, plan["tool_call_id"], decision["tool_call_id"], node["status"]))
    if any(item["applied_at"] is None and not item["approved_call_id"]
           for item in runs.reconcile_rounds(con, rid)):
        return None
    if views.dissolving_nodes(con, run) and not runs.action(con, rid, root["id"], runs.CONSENT_KEY):
        return None

    cards = []
    for card in runs.tasks(con, rid):
        if card["status"] not in ("ready", "todo", "done", "archived"):
            return None
        if any(card[k] is not None for k in ("claim_lock", "worker_pid", "worker_identity",
                                             "review_lock", "review_pid", "review_identity")):
            return None
        cards.append((card["id"], card["generation"], card["status"], card["current_run_id"]))
    if con.execute("SELECT 1 FROM task_runs t JOIN research_cards r ON t.task_id=r.task_id "
                   "WHERE r.run_id=? AND t.status='running' LIMIT 1", (rid,)).fetchone():
        return None
    return _digest((rid, sid, str(home.folded(path)), run["driver_lock"], run["phase"], run["wave"],
                    run["updated_at"], run["limits_json"], approvals, cards, runs.worker_claim_rows(con, rid), balance))


def issue(con, row):
    """Called only from a click on a saved writable Last Order root, before starting the pane."""
    if (row.get("role") != "last-order" or row.get("session_kind") != "foreground"
            or row.get("depth") != 0 or row.get("run_status") != "active" or not row.get("run_id")):
        return None
    rid = row["run_id"]
    with tasks.write_txn(con):
        revision = _revision(con, rid, row["id"], row["path"])
        if revision is None:
            return None
        token = secrets.token_hex(16)
        _event(con, rid, _OPEN, {"fingerprint": _digest(token), "revision": revision})
        return rid, token


def panel_args(row):
    """A fresh pane can still open normally if the board is temporarily unavailable."""
    try:
        with closing(tasks.connect(CFG["db"])) as con:
            ticket = issue(con, row)
        return ["--research-reopen", *ticket] if ticket else []
    except (OSError, ValueError, RuntimeError, sqlite3.Error):
        _LOG.warning("Cannot verify the selected research run for automatic continuation", exc_info=True)
        return []


def _consume(con, ticket):
    rid, token = ticket
    with tasks.write_txn(con):
        latest = con.execute("SELECT kind,payload,created_at FROM events WHERE task_id=? AND kind IN (?,?) "
                             "ORDER BY id DESC LIMIT 1", (rid, _OPEN, _USED)).fetchone()
        if not latest or latest["kind"] != _OPEN or not 0 <= time.time() - latest["created_at"] < _MAX_AGE:
            return None
        saved = json.loads(latest["payload"])
        if not secrets.compare_digest(_digest(token), saved["fingerprint"]):
            return None
        _event(con, rid, _USED, {})
        return saved["revision"]


def _affordable(con, grant):
    # Even a small outstanding reservation could be an unreconciled request.
    # Reopening cannot settle it or infer permission to send a replacement.
    ids = budget.scope(con, grant.run_id)
    if not ids or grant.cap <= 0 or grant.need <= 0 or budget.default_cap() != grant.cap:
        return False
    used = budget.spent(con, task_ids=ids)
    held = budget._held(con, ids, 0)
    return held == 0 and not budget._cap_refused(con, ids, grant.cap) and grant.cap - used >= grant.need


def _request_key(session):
    model = session.model
    return (session.sessionManager.getLeafId(), model.api, model.id, model.provider, model.maxTokens,
            getattr(session, "thinkingLevel", None))


def valid(con, grant, session):
    """Check again inside the driver's write transaction, before acquiring its lease."""
    manager = session.sessionManager
    path = manager.getSessionFile()
    sid = manager.getSessionId()
    return bool(session.isIdle and path and manager.holdsWriter(path) and readSessionHeader(path).get("id") == sid
                and _request_key(session) == grant.request_key
                and _revision(con, grant.run_id, sid, path) == grant.revision and _affordable(con, grant))


async def consume(con, ticket, session):
    if not ticket:
        return None, ""
    rid, _ = ticket
    revision = _consume(con, ticket)
    if revision is None:
        return None, ""
    message = f"研究 {rid} 本次未自动接续。可用 /research status {rid} 查看状态。"
    checked = await recovery.verify_takeover(con, rid)
    if not checked.ok or not checked.verified_stale_lock:
        reason = "另有执行者或窗口仍在工作。" if checked.state == "live" else "无法核实原执行者已退出。"
        return None, reason + message
    sm = session.sessionManager
    path = sm.getSessionFile()
    if (not session.isIdle or not path or not sm.holdsWriter(path)
            or _revision(con, rid, sm.getSessionId(), path) != revision):
        return None, message
    cap = budget.default_cap()
    if not cap:
        interruption = _digest(checked.verified_stale_lock)
        with tasks.write_txn(con):
            prior = con.execute("SELECT payload FROM events WHERE task_id=? AND kind=? ORDER BY id DESC LIMIT 1",
                                (rid, _UNCAPPED)).fetchone()
            if prior and json.loads(prior[0]) == interruption:
                return None, ""
            _event(con, rid, _UNCAPPED, interruption)
        return None, f"研究 {rid} 未设置 token 上限。确认继续请使用 /research resume {rid}。"

    # Estimate the active root projection. The next phase can change its tools or add
    # evidence, so the outgoing request must still pass the normal reservation check.
    model = session.model
    if not getattr(model, "api", None) or not getattr(model, "maxTokens", 0) or answersAsOtherModels(model):
        return None, f"研究 {rid} 暂时无法确定下次请求的模型和额度。请检查模型设置后使用 /research resume {rid}。"
    key = _request_key(session)
    context = {"messages": convertToLlm(sm.buildSessionProjection().messages),
               "systemPrompt": session.systemPrompt, "tools": list(session.agent.state.tools)}
    overrides = runs.session_overrides(runs.get(con, rid))
    options = {"maxTokens": overrides.get("max_output_tokens"), "reasoning": getattr(session, "thinkingLevel", None)}
    estimate = await asyncio.to_thread(metering.request_estimate, model, context, options)
    grant = Grant(rid, revision, cap, estimate["budget_need"], key)
    if not valid(con, grant, session):
        return None, (f"研究 {rid} 状态有变化或剩余额度不足，未自动接续。"
                      f"当前上下文预计至少需要 {grant.need:,} token，可用 /research status {rid} 查看。")
    return grant, ""
