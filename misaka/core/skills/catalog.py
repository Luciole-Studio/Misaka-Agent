"""Typed catalogue for every registered ``misaka skills`` operation.

The CLI parser remains the authority for operation names.  This module records the
product contract for each name and is checked against that parser by
``scripts/check_desktop_actions.py``; a new verb cannot inherit another verb's
permissions or recovery story.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

ParameterKind = Literal["string", "boolean", "integer", "object", "string_list"]
Permission = Literal["local.read", "local.write", "network.read", "network.write"]
NetworkCost = Literal["none", "read", "write"]
ModelCost = Literal["none", "optional", "required"]
Support = Literal["supported", "partial", "restricted"]
ExecutionMode = Literal["read", "preview-execute", "read-or-preview-execute"]


@dataclass(frozen=True, slots=True)
class Parameter:
    name: str
    kind: ParameterKind = "string"
    required: bool = False
    description: str = ""
    choices: tuple[str, ...] = ()

    def public(self) -> dict:
        return {
            "name": self.name,
            "type": self.kind,
            "required": self.required,
            "description": self.description,
            **({"choices": list(self.choices)} if self.choices else {}),
        }


@dataclass(frozen=True, slots=True)
class Cost:
    network: NetworkCost = "none"
    model: ModelCost = "none"
    billing: Literal["none", "provider", "remote"] = "none"

    def public(self) -> dict:
        return {"network": self.network, "model": self.model, "billing": self.billing}


@dataclass(frozen=True, slots=True)
class Operation:
    id: str
    parameters: tuple[Parameter, ...]
    permissions: tuple[Permission, ...]
    cost: Cost
    recipient: str
    gui_path: str
    execution_mode: ExecutionMode
    recovery: str
    support: Support = "supported"
    reason: str = ""

    def public(self) -> dict:
        return {
            "id": self.id,
            "parameters": [item.public() for item in self.parameters],
            "permissions": list(self.permissions),
            "cost": self.cost.public(),
            "recipient": self.recipient,
            "guiPath": self.gui_path,
            "executionMode": self.execution_mode,
            "recovery": self.recovery,
            "support": self.support,
            "reason": self.reason,
        }


def _p(name: str, kind: ParameterKind = "string", required: bool = False,
       description: str = "", choices: tuple[str, ...] = ()) -> Parameter:
    return Parameter(name, kind, required, description, choices)


NAME = _p("name", required=True, description="角色内技能名、版本标识或事务 ID。")
QUERY = _p("query", required=True, description="用户主动提交的检索词。")
SOURCE = _p("source", description="Hub 来源过滤；服务端仍受隐私与离线设置约束。")
CATEGORY = _p("category", description="安装分类或 tap 内的路径。")
FORCE = _p("force", "boolean", description="允许覆盖已有本地修改，不绕过安全扫描。")
RESTORE = _p("restore", "boolean", description="从随包或可选来源恢复原始字节。")
DRY_RUN = _p("dry_run", "boolean", description="只预览，不提交变更。")
REMOTE_ORIGIN = _p("remote_origin", description="远端同步的精确 origin；必须与预览一致。")
ONLINE = _p("online", "boolean", description="仅主动搜索允许把检索词发送给外部来源。")
EXPECTED_DIGEST = _p("expected_digest", required=True, description="generation-status 返回的未变更摘要。")
SNAPSHOT = _p("snapshot", "object", required=True, description="Hub 快照 JSON；服务不接受客户端文件路径。")
REPO = _p("repo", required=True, description="GitHub owner/repo；公开发布在服务中保持禁用。")


def _op(id: str, parameters: tuple[Parameter, ...] = (), *, permissions: tuple[Permission, ...],
        cost: Cost | None = None, recipient: str = "local", gui_path: str = "/skills",
        execution_mode: ExecutionMode = "preview-execute", recovery: str = "ledger-rollback",
        support: Support = "supported", reason: str = "") -> Operation:
    return Operation(id, parameters, permissions, cost or Cost(), recipient, gui_path,
                     execution_mode, recovery, support, reason)


_LOCAL_READ = ("local.read",)
_LOCAL_WRITE = ("local.read", "local.write")
_NETWORK_READ = ("local.read", "network.read")
_NETWORK_IMPORT = ("local.read", "local.write", "network.read")
_NETWORK_WRITE = ("local.read", "local.write", "network.read", "network.write")

OPERATIONS: tuple[Operation, ...] = (
    _op("list", permissions=_LOCAL_READ, execution_mode="read", recovery="none"),
    _op("scan", permissions=_LOCAL_READ, cost=Cost(), recipient="local",
        execution_mode="read", recovery="none"),
    _op("pending", permissions=_LOCAL_READ, execution_mode="read", recovery="none"),
    _op("approve", (NAME,), permissions=_LOCAL_WRITE, recovery="ledger-rollback"),
    _op("reject", (NAME,), permissions=_LOCAL_WRITE, recovery="pending-record"),
    _op("ledger", permissions=_LOCAL_READ, execution_mode="read", recovery="none"),
    _op("rollback", (NAME,), permissions=_LOCAL_WRITE, recovery="ledger-rollback"),
    _op("mode", (_p("name", choices=("off", "forbid", "ask", "allow"),
                    description="省略时读取当前写入策略。"),),
        permissions=_LOCAL_WRITE, gui_path="/settings", execution_mode="read-or-preview-execute",
        recovery="configuration-reversible"),
    _op("usage", permissions=_LOCAL_READ, execution_mode="read", recovery="none"),
    _op("adopt", (NAME,), permissions=_LOCAL_WRITE, recovery="usage-state-reversible"),
    _op("pin", (NAME,), permissions=_LOCAL_WRITE, recovery="usage-state-reversible"),
    _op("unpin", (NAME,), permissions=_LOCAL_WRITE, recovery="usage-state-reversible"),
    _op("archive", (NAME,), permissions=_LOCAL_WRITE, recovery="archive-restore"),
    _op("restore", (NAME,), permissions=_LOCAL_WRITE, recovery="archive-restore"),
    _op("audit", (NAME,), permissions=_LOCAL_READ, execution_mode="read", recovery="none"),
    _op("setup", (NAME,), permissions=_LOCAL_READ, execution_mode="read", recovery="none",
        support="partial", reason="服务只读检查依赖与凭据状态，不收集密钥或运行安装脚本。"),
    _op("hub-browse", permissions=_LOCAL_READ, execution_mode="read",
        recovery="none", support="partial", reason="桌面浏览只读本机市场缓存；自动刷新沿用现有 market 缓存策略。"),
    _op("hub-search", (QUERY, ONLINE), permissions=_LOCAL_READ,
        cost=Cost(network="read"), recipient="selected-market-sources", execution_mode="read",
        recovery="none"),
    _op("hub-inspect", (_p("name", description="Hub 标识；与 location 至少提供一个。"),
                        _p("location", description="可选的公开 GitHub 位置，用于显式检查。"),),
        permissions=_LOCAL_READ, cost=Cost(network="read"), recipient="selected-market-sources",
        execution_mode="read", recovery="none"),
    _op("hub-install", (NAME, _p("version", description="可选：已审核 market 缓存的精确版本。"), CATEGORY, FORCE, SOURCE), permissions=_NETWORK_IMPORT,
        cost=Cost(network="read"), recipient="role-skills", recovery="ledger-rollback"),
    _op("hub-installed", permissions=_LOCAL_READ, execution_mode="read", recovery="none"),
    _op("hub-uninstall", (NAME,), permissions=_LOCAL_WRITE, recovery="ledger-rollback"),
    _op("hub-update", (NAME, FORCE, SOURCE), permissions=_NETWORK_IMPORT,
        cost=Cost(network="read"), recipient="role-skills", recovery="ledger-rollback"),
    _op("hub-update-check", (SOURCE,), permissions=_NETWORK_READ, cost=Cost(network="read"),
        recipient="selected-market-sources", execution_mode="read", recovery="none"),
    _op("hub-snapshot-export", permissions=_LOCAL_READ, execution_mode="read", recovery="none"),
    _op("hub-snapshot-import", (SNAPSHOT, FORCE), permissions=_NETWORK_IMPORT,
        cost=Cost(network="read"), recipient="role-skills", recovery="ledger-rollback"),
    _op("hub-publish", (NAME, REPO), permissions=_NETWORK_WRITE, cost=Cost(network="write", billing="remote"),
        recipient="github-public", recovery="remote-manual", support="restricted",
        reason="服务不执行第三方代码，也不替作者公开投稿；仅保留 CLI 的受限登记。"),
    _op("tap-add", (NAME, CATEGORY), permissions=_LOCAL_WRITE, recipient="role-skills",
        recovery="ledger-rollback"),
    _op("tap-list", permissions=_LOCAL_READ, execution_mode="read", recovery="none"),
    _op("tap-remove", (NAME,), permissions=_LOCAL_WRITE, recovery="ledger-rollback"),
    _op("bundled-sync", permissions=_LOCAL_WRITE, recovery="ledger-rollback"),
    _op("bundled-diff", (NAME,), permissions=_LOCAL_READ, execution_mode="read", recovery="none"),
    _op("bundled-modified", permissions=_LOCAL_READ, execution_mode="read", recovery="none"),
    _op("bundled-opt-in", permissions=_LOCAL_WRITE, recovery="configuration-reversible"),
    _op("bundled-opt-out", permissions=_LOCAL_WRITE, recovery="configuration-reversible"),
    _op("bundled-remove", (DRY_RUN,), permissions=_LOCAL_WRITE, recovery="ledger-rollback"),
    _op("bundled-reset", (NAME, RESTORE), permissions=_LOCAL_WRITE, recovery="ledger-rollback"),
    _op("optional-list", permissions=_LOCAL_READ, execution_mode="read", recovery="none"),
    _op("optional-restore", (NAME, RESTORE), permissions=_LOCAL_WRITE, recovery="ledger-rollback"),
    _op("sync-on", (NAME,), permissions=_LOCAL_WRITE, recovery="usage-state-reversible"),
    _op("sync-off", (NAME,), permissions=_LOCAL_WRITE, recovery="usage-state-reversible"),
    _op("sync-device", (NAME,), permissions=_LOCAL_WRITE, recipient="configured-sync-service",
        recovery="configuration-reversible"),
    _op("sync-pull", (REMOTE_ORIGIN,), permissions=_NETWORK_IMPORT, cost=Cost(network="read"),
        recipient="configured-sync-service", recovery="ledger-rollback"),
    _op("sync-push", (REMOTE_ORIGIN,), permissions=_NETWORK_WRITE, cost=Cost(network="write", billing="remote"),
        recipient="configured-sync-service", recovery="remote-reconciliation"),
    _op("sync-status", permissions=_LOCAL_READ, execution_mode="read", recovery="none"),
    _op("org-clear", permissions=_LOCAL_WRITE, recipient="role-skills", recovery="configuration-reversible"),
    _op("org-propose", (NAME, REMOTE_ORIGIN), permissions=_NETWORK_WRITE,
        cost=Cost(network="write", billing="remote"), recipient="configured-organization",
        recovery="remote-reconciliation"),
    _op("org-pull", (REMOTE_ORIGIN,), permissions=_NETWORK_IMPORT, cost=Cost(network="read"),
        recipient="configured-organization", recovery="ledger-rollback"),
    _op("curator-status", permissions=_LOCAL_READ, execution_mode="read", recovery="none"),
    _op("curator-run", (DRY_RUN, _p("consolidate", "boolean", description="可选模型辅助整理；默认关闭。")),
        permissions=_LOCAL_WRITE, cost=Cost(model="optional", billing="provider"),
        recipient="role-skills", recovery="backup-restore"),
    _op("curator-pause", permissions=_LOCAL_WRITE, recovery="configuration-reversible"),
    _op("curator-resume", permissions=_LOCAL_WRITE, recovery="configuration-reversible"),
    _op("generation-activate", (EXPECTED_DIGEST,), permissions=_LOCAL_WRITE,
        recipient="role-skills", recovery="ledger-rollback"),
    _op("generation-status", permissions=_LOCAL_READ, execution_mode="read", recovery="none"),
    _op("backup", (_p("reason", description="备份原因，仅写入清单。"),
                   _p("protect_ids", "string_list", description="整理备份不得裁掉的 ID。")),
        permissions=_LOCAL_WRITE, recovery="backup-restore"),
    _op("backups", permissions=_LOCAL_READ, execution_mode="read", recovery="none"),
    _op("restore-backup", (NAME,), permissions=_LOCAL_WRITE, recovery="backup-restore"),
)

BY_ID: dict[str, Operation] = {item.id: item for item in OPERATIONS}


def validate(observed) -> None:
    """Fail closed when the CLI and the reviewed typed catalogue drift apart."""
    names = [item.id for item in OPERATIONS]
    if len(names) != len(set(names)) or len(names) != len(BY_ID):
        raise ValueError("Skills 操作目录存在重复编号。")
    actual = set(observed)
    registered = set(names)
    new = sorted(actual - registered)
    missing = sorted(registered - actual)
    if new or missing:
        raise ValueError(f"Skills 操作未登记 {new}，已撤下 {missing}")
    for item in OPERATIONS:
        if not item.permissions or not item.gui_path or not item.recovery:
            raise ValueError(f"Skills 操作目录不完整：{item.id}")
        parameter_names = [parameter.name for parameter in item.parameters]
        if len(parameter_names) != len(set(parameter_names)):
            raise ValueError(f"Skills 操作参数重复：{item.id}")


def get(operation: str) -> Operation:
    try:
        return BY_ID[operation]
    except KeyError:
        raise ValueError(f"未知 Skills 操作：{operation}") from None


def public_catalog() -> list[dict]:
    return [item.public() for item in OPERATIONS]
