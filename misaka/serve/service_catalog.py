"""Typed, side-effect-free catalog for Web operations and MCP account services.

Web's twenty CLI operations and MCP's account/tool operations are deliberately
counted separately.  The catalog is metadata only: listing it never reads user
configuration, contacts a provider, or executes a command.
"""

from __future__ import annotations

from .contracts import (
    CostSpec,
    OperationSpec,
    ParameterSpec,
    ProviderCapability,
    ServiceCatalog,
)


def _parameter(name, kind="string", *, required=False, secret=False, description="", choices=()):
    return ParameterSpec(
        name=name,
        type=kind,
        required=required,
        secret=secret,
        description=description,
        choices=list(choices),
    )


def _operation(
    ident,
    service,
    parameters,
    permission,
    *,
    billing="none",
    confirmation=False,
    note="",
    recipients=(),
    gui_path="/connections",
    mode="read",
    recovery="只读操作可重复查询；失败不改变配置。",
    status="supported",
):
    return OperationSpec(
        id=ident,
        service=service,
        parameters=list(parameters),
        permission=permission,
        cost=CostSpec(billing=billing, confirmation=confirmation, note=note),
        recipients=list(recipients),
        guiPath=gui_path,
        executionMode=mode,
        recovery=recovery,
        status=status,
    )


_WEB = [
    _operation(
        "web.configure", "web", [], "local-read", mode="interactive",
        recipients=("local",),
        recovery="桌面返回可编辑目录；实际修改逐项预览，不启动交互终端。",
    ),
    _operation(
        "web.status", "web", [], "local-read", recipients=("local",),
        recovery="仅读取本机配置、凭据是否存在和进程离线状态，不测试远端。",
    ),
    _operation(
        "web.set", "web", [
            _parameter("key", required=True, description="配置键，最多两层。"),
            _parameter("value", required=True, secret=True, description="新值；响应只显示脱敏预览。"),
        ], "local-write", mode="preview-confirm", confirmation=True, recipients=("local",),
        recovery="确认前不写入；同请求编号同内容返回原回执，异内容拒绝。",
    ),
    _operation(
        "web.unset", "web", [_parameter("key", required=True)], "local-write",
        mode="preview-confirm", confirmation=True, recipients=("local",),
        recovery="确认前不写入；撤销后重新读取继承值。",
    ),
    _operation(
        "web.providers", "web", [], "local-read", recipients=("local",),
        recovery="只列已注册提供者及本机可用性，不发送检索词。",
    ),
    _operation(
        "web.setup", "web", [
            _parameter("provider", required=True),
            _parameter("capability", choices=("search", "extract", "both")),
            _parameter("tier", choices=("auto", "free", "paid")),
            _parameter("credentialRefs", "object", description="本机凭据引用，不返回其值。"),
        ], "local-write", billing="provider", confirmation=True, mode="preview-confirm",
        recipients=("selected-provider",),
        recovery="只保存选择；不自动安装依赖，OAuth 登录另走官方通道。",
    ),
    _operation(
        "web.enable", "web", [_parameter("provider", required=True)], "local-write",
        mode="preview-confirm", confirmation=True, recipients=("local",),
        recovery="确认后启用；不隐式选择替代提供者。",
    ),
    _operation(
        "web.disable", "web", [_parameter("provider", required=True)], "local-write",
        mode="preview-confirm", confirmation=True, recipients=("local",),
        recovery="确认后停用；不删除凭据或切换当前后端。",
    ),
    _operation(
        "web.accounts", "web", [], "local-read", recipients=("local",),
        recovery="只列本机账户标签和授权类型，不输出令牌。",
    ),
    _operation(
        "web.login", "web", [
            _parameter("account"), _parameter("provider", choices=("xai",)),
            _parameter("ticket", description="官方设备授权轮询票据。"),
        ], "oauth", billing="subscription", confirmation=True, mode="oauth",
        recipients=("official-provider",),
        recovery="只走官方授权；取消或失败不保存不完整凭据。",
    ),
    _operation(
        "web.logout", "web", [_parameter("account")], "local-write",
        mode="preview-confirm", confirmation=True, recipients=("local",),
        recovery="确认后撤销本机授权；远端会话不由桌面接管。",
    ),
    _operation(
        "web.browser-status", "web", [], "local-read", recipients=("local",),
        recovery="只读路由状态；不附着或接管浏览器。", status="restricted",
    ),
    _operation(
        "web.browser-providers", "web", [], "local-read", recipients=("local",),
        recovery="只读适配器目录；不启动云浏览器。", status="restricted",
    ),
    _operation(
        "web.browser-setup", "web", [_parameter("provider", required=True)], "local-write",
        mode="preview-confirm", confirmation=True, recipients=("browser-provider",),
        recovery="桌面不写外部浏览器配置。", status="restricted",
    ),
    _operation(
        "web.browser-install", "web", [
            _parameter("provider", required=True, choices=("agent-browser", "browser-use")),
        ], "external-write", billing="provider", confirmation=True, mode="preview-confirm",
        recipients=("package-registry",), recovery="桌面不自动下载或安装浏览器依赖。", status="restricted",
    ),
    _operation(
        "web.browser-connect", "web", [_parameter("endpoint", required=True, secret=True)],
        "external-write", confirmation=True, mode="preview-confirm", recipients=("browser-session",),
        recovery="桌面不接管外部浏览器或网关会话。", status="restricted",
    ),
    _operation(
        "web.browser-disconnect", "web", [], "local-write", confirmation=True,
        mode="preview-confirm", recipients=("browser-session",),
        recovery="桌面不终止外部浏览器；只读状态仍可查询。", status="restricted",
    ),
    _operation(
        "web.gateway-login", "web", [], "oauth", billing="subscription", confirmation=True,
        mode="oauth", recipients=("official-gateway",),
        recovery="桌面不接管网关授权；耗尽不得转 API 计费。", status="restricted",
    ),
    _operation(
        "web.gateway-logout", "web", [], "local-write", confirmation=True,
        mode="preview-confirm", recipients=("gateway-session",),
        recovery="桌面不撤销外部网关会话。", status="restricted",
    ),
    _operation(
        "web.gateway-status", "web", [], "external-read", billing="subscription",
        recipients=("gateway",), recovery="桌面不主动探测网关额度或会话。", status="restricted",
    ),
]

_MCP = [
    _operation(
        "mcp.accounts.add", "mcp", [
            _parameter("provider", required=True, choices=("github", "notion", "obsidian", "zotero", "folder", "generic")),
            _parameter("account", required=True),
            _parameter("url"), _parameter("path"), _parameter("credentialRef", secret=True),
        ], "external-write", confirmation=True, mode="confirmed-receipt",
        recipients=("selected-provider",), recovery="添加生成账户回执；失败不发布半成品连接。",
    ),
    _operation(
        "mcp.accounts.list", "mcp", [], "local-read", recipients=("local",),
        recovery="只读本机账户、选择和授权摘要，不输出凭据。",
    ),
    _operation(
        "mcp.accounts.select", "mcp", [
            _parameter("tool", required=True), _parameter("connection", required=True),
        ], "local-write", confirmation=True, mode="confirmed-receipt", recipients=("local",),
        recovery="选择写入回执；重连或撤权后选择失效并拒绝调用。",
    ),
    _operation(
        "mcp.accounts.reconnect", "mcp", [_parameter("connection", required=True)],
        "external-read", billing="provider", confirmation=True, mode="confirmed-receipt",
        recipients=("selected-provider",), recovery="重新发现工具并替换连接版本；旧待确认操作失效。",
    ),
    _operation(
        "mcp.accounts.revoke", "mcp", [_parameter("connection", required=True)],
        "local-write", confirmation=True, mode="confirmed-receipt", recipients=("local",),
        recovery="撤销本机凭据；下一次调用拒绝，进行中的调用按未知结果处理。",
    ),
    _operation(
        "mcp.tools.search", "mcp", [_parameter("query")], "local-read", recipients=("local",),
        recovery="只检索本机工具目录；主动远端检索必须另行预览确认。",
    ),
    _operation(
        "mcp.tools.preview", "mcp", [
            _parameter("tool", required=True), _parameter("args", "object", required=True),
            _parameter("connection"), _parameter("role"),
        ], "local-read", recipients=("local",),
        recovery="生成绑定账户、参数、权限、费用和内容摘要的回执，不调用工具。",
    ),
    _operation(
        "mcp.tools.confirm", "mcp", [
            _parameter("id", required=True), _parameter("digest", required=True),
        ], "external-write", billing="provider", confirmation=True, mode="preview-confirm",
        recipients=("selected-account",),
        recovery="只执行一次；重复同内容返回原回执，未知结果禁止自动重发。",
    ),
    _operation(
        "mcp.tools.reconcile", "mcp", [
            _parameter("id", required=True), _parameter("digest", required=True),
        ], "external-read", billing="provider", recipients=("selected-account",),
        recovery="先查目标回执；无法证明内容一致时保持未知，不重放写入。",
    ),
    _operation(
        "mcp.tools.lookup", "mcp", [_parameter("id", required=True)], "local-read",
        recipients=("local",), recovery="按回执编号读取本机操作状态和脱敏结果。",
    ),
    _operation(
        "mcp.tools.import", "mcp", [
            _parameter("connection", required=True), _parameter("path", required=True),
        ], "local-write", confirmation=True, mode="preview-confirm", recipients=("local-project",),
        recovery="导入生成材料与操作回执；重复内容复用原版本。",
    ),
    _operation(
        "mcp.roles.grant", "mcp", [
            _parameter("connection", required=True), _parameter("role", required=True),
            _parameter("access", "array", required=True, choices=("read", "write")),
        ], "local-write", confirmation=True, mode="confirmed-receipt", recipients=("local",),
        recovery="授权逐次确认；只扩到指定账户和角色。",
    ),
    _operation(
        "mcp.roles.revoke", "mcp", [
            _parameter("connection", required=True), _parameter("role", required=True),
        ], "local-write", confirmation=True, mode="confirmed-receipt", recipients=("local",),
        recovery="撤销后下一次调用立即拒绝；不撤回已发生的远端副作用。",
    ),
]

_PROVIDERS = [
    ProviderCapability(
        id="github", accounts=["add", "list", "select", "reconnect", "revoke"],
        tools=["search_repositories", "search_code", "search_issues", "issue_read", "get_file_contents"],
        defaultAccess="read-only", writeApproval=True, offline="unavailable",
        credentialStorage="system-vault", recovery="只读工具可重连；写入未开放，未知结果不重放。",
    ),
    ProviderCapability(
        id="notion", accounts=["add", "list", "select", "reconnect", "revoke"],
        tools=["notion-search", "notion-fetch", "notion-create-pages"],
        defaultAccess="read-only", writeApproval=True, offline="unavailable",
        credentialStorage="system-vault", recovery="OAuth 回调后保存；写入未知先回查，不自动重发。",
    ),
    ProviderCapability(
        id="obsidian", accounts=["add", "list", "select", "reconnect", "revoke"],
        tools=["search_notes", "read_note", "create_note", "import_file"],
        defaultAccess="read-only", writeApproval=True, offline="local-only",
        credentialStorage="local-reference", recovery="按路径和内容摘要回查；重连重新扫描本机库。",
    ),
    ProviderCapability(
        id="zotero", accounts=["add", "list", "select", "reconnect", "revoke"],
        tools=["zotero.read", "zotero.create", "zotero.note"],
        defaultAccess="read-only", writeApproval=True, offline="local-only",
        credentialStorage="local-reference", recovery="使用本机授权与确定性条目键回查；未知不重放。",
    ),
    ProviderCapability(
        id="folder", accounts=["add", "list", "select", "reconnect", "revoke"],
        tools=["search_files", "read_file", "import_file"],
        defaultAccess="read-only", writeApproval=True, offline="local-only",
        credentialStorage="local-reference", recovery="只访问明确选择且未重定向的目录；导入按摘要复用。",
    ),
    ProviderCapability(
        id="generic", accounts=["add", "list", "select", "reconnect", "revoke"],
        tools=["server-declared-read", "server-declared-create-note-item"],
        defaultAccess="read-only", writeApproval=True, offline="unavailable",
        credentialStorage="system-vault", recovery="未知结果先回查；服务无可靠回查能力时保持未知。",
    ),
]


def _coverage(operations):
    return {
        "total": len(operations),
        "supported": sum(item.status == "supported" for item in operations),
        "restricted": sum(item.status == "restricted" for item in operations),
        "read": sum(item.permission in {"local-read", "external-read"} for item in operations),
        "write": sum(item.permission in {"local-write", "external-write", "oauth"} for item in operations),
    }


def catalog() -> ServiceCatalog:
    """Return a fresh catalog. No configuration, credentials or network are touched."""

    return ServiceCatalog(
        web=list(_WEB),
        mcp=list(_MCP),
        providers=list(_PROVIDERS),
        coverage={"web": _coverage(_WEB), "mcp": _coverage(_MCP)},
        defaultAccess="read-only",
        writeFlow=["preview", "confirmation", "execute"],
        unknownResultPolicy="先查回执；无法核对时保持未知，不自动重发。",
    )


__all__ = ["catalog"]
