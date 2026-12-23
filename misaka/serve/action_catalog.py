"""The action id never depends on the language of a menu or on model output.

The catalog is the single public description of every desktop action.  It stays
additive: the original id/alias/labels/effect/unavailable fields remain unchanged,
while the contract fields tell a client which typed parameters, authority,
recipient and recovery rules apply before it calls a v1 endpoint.
"""

from __future__ import annotations

from copy import deepcopy

# id | slash alias | Chinese | Japanese | English
_ACTIONS = """search.all|search|跨项目搜索|プロジェクト横断検索|Search all projects
extract|find|本地检索|ローカル検索|Find in materials
chat|chat|对话|チャット|Chat
research|research|新建研究|調査を開始|Plan research
research.deep|research deep|深度研究|詳細な調査|Deep research
research.graph|research graph|多分支研究与并行复核|分岐調査と並列レビュー|Research graph and parallel review
research.history|research status|研究进度与历史|調査の履歴|Research history
board|board|项目与待办|プロジェクトとタスク|Projects and tasks
links|project|连接已有 CLI 项目|CLI プロジェクトに接続|Connect CLI project
doc.add|doc add|导入文献|資料を追加|Import documents
doc.list|doc list|材料库|資料一覧|Library
doc.verify|doc verify|逐字核对引文|原文と照合|Verify quotation
read|read|原文与共读|資料を読む|Read together
read.overview|read overview|快速了解|概要をつかむ|Overview
read.reconstruct|read reconstruct|梳理论证|論証の再構成|Reconstruct argument
read.presuppose|read presuppose|追问前提|前提を問う|Question assumptions
read.transform|read transform|换角度|視点を変える|Change perspective
read.compare|read compare|比较文献与阅读分支|資料と分岐を比較|Compare readings
read.translate|read translate|理论转译|理論の言葉で読み替える|Translate concepts
read.reread|read reread|重读|再読|Reread
read.generate|read generate|继续提问|問いを広げる|Develop questions
skill|skill|使用研究方法|手法を選ぶ|Choose a method
bundles|bundles|方法组合|手法の組み合わせ|Method bundles
market|skills|插件市场|プラグイン市場|Skill marketplace
connections|mcp|资料连接与工具|コネクタとツール|Connections and tools
model.presets|moa|多模型协作预设|複数モデルの設定|Model presets
models|model|模型与服务|モデルとサービス|Models and services
thinking|thinking|推理强度与窗口|推論とコンテキスト|Reasoning and context
task|task|项目任务板|タスクボード|Task board
sister|sister|联系成员|メンバーに連絡|Contact a member
team|create|成员与协作|メンバーと共同作業|Team
session.new|new|新对话|新しいチャット|New chat
session.resume|resume|查找对话|チャットを検索|Find a chat
session.tree|tree|原生会话树|会話ツリー|Session tree
session.clone|clone|复制整段对话|会話を複製|Clone chat
session.fork|fork|从一轮对话分支|会話を分岐|Fork a chat
session.compact|compact|手动压缩上下文|コンテキストを要約|Compact context
session.carry|new --carry|带摘要新开对话|要約から新規チャット|Start with summary
session.organize|name|整理对话与摘要|会話を整理|Organize chat
session.usage|usage|上下文与用量|使用量|Context and usage
session.copy|copy|复制最后回复|最後の回答をコピー|Copy last reply
session.export|export|导出对话|会話をエクスポート|Export conversation
settings|settings|设置|設定|Settings
appearance|theme|外观与背景|外観と背景|Appearance and background
maintenance|doctor|诊断与更新|診断と更新|Diagnostics and updates
help|help|互动教程|チュートリアル|Tutorial
feedback|feedback|反馈与建议|フィードバック|Send feedback"""
SESSION_CHANGES = {"session.clone", "session.fork", "session.compact"}
READ_ONLY = {"session.tree", "doc.verify"}
CONTRACT_VERSION = 1


def _parameter(name, kind, *, required=False, default=None, options=None, **bounds):
    return {
        "name": name,
        "type": kind,
        "required": required,
        "default": default,
        "options": options,
        "descriptionKey": f"actions.{name}.description",
        **bounds,
    }


def _sources(*, required=False):
    return _parameter(
        "sourceIds", "identifier[]", required=required, default=[],
        minItems=1 if required else 0, maxItems=12,
    )


def _text(*, required=False, maximum=32000):
    return _parameter(
        "text", "string", required=required, default="", maxLength=maximum,
    )


def _question(*, required=False):
    return _parameter(
        "question", "string", required=required, default="", maxLength=8000,
    )


def _model():
    return _parameter("model", "string", default=None, maxLength=650)


def _settings():
    return _parameter("generationSettings", "settings", default={})


def _research_parameters(*, graph=False):
    values = [
        _question(), _sources(),
        _parameter("maxCalls", "integer", default=None, minimum=1, maximum=2**63 - 1),
        _parameter("maxNodes", "integer", default=6, minimum=1, maximum=30),
        _parameter("maxDepth", "integer", default=1, minimum=1, maximum=5),
        _parameter("parallel", "integer", default=1, minimum=1, maximum=4),
        _parameter("sisterParallel", "integer", default=2, minimum=1, maximum=4),
        _parameter(
            "outputLanguage", "string", default=None, options=["zh-CN", "en", "ja"]
        ),
    ]
    if graph:
        values.append(_parameter("mode", "string", default="deep", options=["standard", "deep"]))
    return values


def _reading_parameters():
    return [
        _sources(required=True), _question(),
        _parameter("readingId", "identifier", default=None),
        _parameter("nodeId", "identifier", default=None),
        _parameter("focus", "string", default="", maxLength=4000),
        _parameter("lenses", "string[]", default=[], maxItems=4),
        _parameter("using", "identifier[]", default=[], maxItems=8),
        _parameter("limit", "integer", default=12, minimum=1, maximum=5000),
        _model(),
    ]


def _contract(
    *, parameters=(), model=False, allowed_models="none", overrides=(),
    model_source="none", capabilities=("workspaces",), materials="none",
    members="none", external=False, cost="zero", budget="none",
    recipient="local", selection="none", handler="client", native=False,
    writes=False, side_effects="none", event_kind=None, delegate=None,
):
    return {
        "contractVersion": CONTRACT_VERSION,
        "parameters": list(parameters),
        "modelPolicy": {
            "requiresModel": model,
            "allowedModels": allowed_models,
            "allowModelOverride": "model" in overrides,
            "allowReasoningOverride": "reasoning" in overrides,
            "allowContextWindowOverride": "contextWindow" in overrides,
            "allowMaxOutputOverride": "maxOutput" in overrides,
            "source": model_source,
        },
        "permission": {
            "capabilities": list(capabilities),
            "workspace": "required",
            "materials": materials,
            "members": members,
            "external": external,
        },
        "cost": {
            "kind": cost,
            "modelCalls": 0 if cost == "zero" else None,
            "budgetSource": budget,
            "mayIncurProviderFee": cost != "zero",
        },
        "recipient": {"kind": recipient, "selection": selection},
        "guiPath": None,
        "execution": {
            "mode": "native" if native else "client",
            "preview": "/api/v1/actions/preview",
            "execute": "/api/v1/actions/execute",
            "handler": handler,
            "sideEffects": side_effects,
            "writes": writes,
            "eventKind": event_kind,
            "delegateRoute": delegate,
        },
        "recovery": {
            "duplicateRequest": "return-original-receipt",
            "sameIdDifferentContent": "conflict",
            "unknownReceipt": "inspect-before-manual-retry",
            "staleRevision": "refresh-and-preview",
            "confirmation": "digest-bound",
            "receiptRoute": "/api/v1/receipts/{requestId}",
        },
    }


# Every row is a product decision.  Shared helpers only remove repetition; the
# emitted catalog still contains every required field for every action.
_CONTRACTS = {
    "search.all": _contract(
        parameters=[_parameter("term", "string", default="", maxLength=128)],
        capabilities=("projectSearch",), delegate="/api/v1/search",
    ),
    "extract": _contract(
        parameters=[_text(required=True), _sources(required=True)],
        capabilities=("sessions", "deskMaterials"), materials="selected",
        delegate="/api/v1/sessions/{sessionId}/commands",
    ),
    "chat": _contract(
        parameters=[_text(), _sources(), _model(), _settings(),
                    _parameter("expectedProvider", "string", default=None, maxLength=128),
                    _parameter("expectedModel", "string", default=None, maxLength=512)],
        model=True, allowed_models="configured",
        overrides=("model", "reasoning", "contextWindow", "maxOutput"),
        model_source="project-preferences", capabilities=("sessions", "generationSettings"),
        materials="selected", external=True, cost="possible", budget="per-turn",
        recipient="external", selection="configured-service",
        delegate="/api/v1/sessions/{sessionId}/commands",
    ),
    "research": _contract(
        parameters=_research_parameters(), model=True, allowed_models="confirmed-roles",
        model_source="confirmed-plan", capabilities=("research",), materials="approved-run",
        members="project-roster", external=True, cost="possible", budget="run-limit",
        recipient="external", selection="confirmed-service", delegate="/api/v1/research/runs",
    ),
    "research.deep": _contract(
        parameters=_research_parameters(), model=True, allowed_models="confirmed-roles",
        model_source="confirmed-plan", capabilities=("research",), materials="approved-run",
        members="project-roster", external=True, cost="possible", budget="run-limit",
        recipient="external", selection="confirmed-service", delegate="/api/v1/research/runs",
    ),
    "research.graph": _contract(
        parameters=_research_parameters(graph=True), model=True, allowed_models="confirmed-roles",
        model_source="confirmed-plan", capabilities=("research", "researchGraph"),
        materials="approved-run", members="project-roster", external=True,
        cost="possible", budget="run-limit", recipient="external",
        selection="confirmed-service", delegate="/api/v1/research/runs",
    ),
    "research.history": _contract(
        parameters=[_parameter("runId", "identifier", default=None)],
        capabilities=("research",), delegate="/api/v1/research/runs",
    ),
    "board": _contract(capabilities=("desk",), delegate="/api/v1/workspaces/{id}/desk"),
    "links": _contract(
        parameters=[_parameter("directoryGrant", "identifier", default=None)],
        capabilities=("projectLinks",), delegate="/api/v1/workspaces/{id}/project-link",
    ),
    "doc.add": _contract(
        capabilities=("deskMaterials",), delegate="/api/v1/workspaces/{id}/materials",
    ),
    "doc.list": _contract(
        capabilities=("deskMaterials",), delegate="/api/v1/workspaces/{id}/materials",
    ),
    "doc.verify": _contract(
        parameters=[_sources(required=True),
                    _parameter("quote", "string", required=True, default="", maxLength=4096)],
        capabilities=("deskMaterials",), materials="selected", handler="verify",
        native=True, side_effects="local-read",
    ),
    "read": _contract(
        parameters=_reading_parameters(), model=True, allowed_models="selected",
        overrides=("model",), model_source="project-preferences",
        capabilities=("nativeReading",), materials="selected", external=True,
        cost="possible", budget="reading-limit", recipient="external",
        selection="selected-service", delegate="/api/v1/workspaces/{id}/reading-graph",
    ),
    "read.overview": _contract(
        parameters=_reading_parameters(), model=True, allowed_models="selected",
        overrides=("model",), model_source="project-preferences",
        capabilities=("nativeReading",), materials="selected", external=True,
        cost="possible", budget="reading-limit", recipient="external",
        selection="selected-service", delegate="/api/v1/workspaces/{id}/reading-graph",
    ),
    "read.reconstruct": _contract(
        parameters=_reading_parameters(), model=True, allowed_models="selected",
        overrides=("model",), model_source="project-preferences",
        capabilities=("nativeReading",), materials="selected", external=True,
        cost="possible", budget="reading-limit", recipient="external",
        selection="selected-service", delegate="/api/v1/workspaces/{id}/reading-graph",
    ),
    "read.presuppose": _contract(
        parameters=_reading_parameters(), model=True, allowed_models="selected",
        overrides=("model",), model_source="project-preferences",
        capabilities=("nativeReading",), materials="selected", external=True,
        cost="possible", budget="reading-limit", recipient="external",
        selection="selected-service", delegate="/api/v1/workspaces/{id}/reading-graph",
    ),
    "read.transform": _contract(
        parameters=_reading_parameters(), model=True, allowed_models="selected",
        overrides=("model",), model_source="project-preferences",
        capabilities=("nativeReading",), materials="selected", external=True,
        cost="possible", budget="reading-limit", recipient="external",
        selection="selected-service", delegate="/api/v1/workspaces/{id}/reading-graph",
    ),
    "read.compare": _contract(
        parameters=_reading_parameters(), model=True, allowed_models="selected",
        overrides=("model",), model_source="project-preferences",
        capabilities=("nativeReading",), materials="selected", external=True,
        cost="possible", budget="reading-limit", recipient="external",
        selection="selected-service", delegate="/api/v1/workspaces/{id}/reading-graph",
    ),
    "read.translate": _contract(
        parameters=_reading_parameters(), model=True, allowed_models="selected",
        overrides=("model",), model_source="project-preferences",
        capabilities=("nativeReading",), materials="selected", external=True,
        cost="possible", budget="reading-limit", recipient="external",
        selection="selected-service", delegate="/api/v1/workspaces/{id}/reading-graph",
    ),
    "read.reread": _contract(
        parameters=_reading_parameters(), model=True, allowed_models="selected",
        overrides=("model",), model_source="project-preferences",
        capabilities=("nativeReading",), materials="selected", external=True,
        cost="possible", budget="reading-limit", recipient="external",
        selection="selected-service", delegate="/api/v1/workspaces/{id}/reading-graph",
    ),
    "read.generate": _contract(
        parameters=_reading_parameters(), model=True, allowed_models="selected",
        overrides=("model",), model_source="project-preferences",
        capabilities=("nativeReading",), materials="selected", external=True,
        cost="possible", budget="reading-limit", recipient="external",
        selection="selected-service", delegate="/api/v1/workspaces/{id}/reading-graph",
    ),
    "skill": _contract(
        parameters=[_parameter("methodId", "identifier", default=None)],
        capabilities=("market",), delegate="/api/v1/workspaces/{id}/market",
    ),
    "bundles": _contract(
        parameters=[_parameter("bundleId", "identifier", default=None)],
        capabilities=("market",), delegate="/api/v1/workspaces/{id}/market",
    ),
    "market": _contract(
        parameters=[_parameter("query", "string", default="", maxLength=4000)],
        capabilities=("market",), external=True, recipient="external",
        selection="approved-service", delegate="/api/v1/workspaces/{id}/market",
    ),
    "connections": _contract(
        parameters=[_parameter("connectionId", "identifier", default=None)],
        capabilities=("connections", "toolBindings"), external=True,
        recipient="external", selection="approved-service",
    ),
    "model.presets": _contract(
        parameters=[_parameter("presetId", "identifier", default=None)],
        capabilities=("modelPresets",), delegate="/api/v1/setup/model-presets",
    ),
    "models": _contract(
        parameters=[_model()], capabilities=("setup", "modelCapabilities"),
        delegate="/api/v1/setup",
    ),
    "thinking": _contract(
        parameters=[_settings()], capabilities=("modelControls", "generationSettings"),
    ),
    "task": _contract(
        parameters=[_parameter("taskId", "identifier", default=None)],
        capabilities=("teamActions",), delegate="/api/v1/workspaces/{id}/team",
    ),
    "sister": _contract(
        parameters=[_parameter("member", "identifier", required=True),
                    _text(maximum=8000),
                    _parameter("taskId", "identifier", default=None),
                    _parameter("carry", "boolean", default=False)],
        model=True, allowed_models="member-role", model_source="project-preferences",
        capabilities=("teamActions",), members="selected", external=True,
        cost="possible", budget="one-per-send", recipient="member",
        selection="member-parameter", delegate="/api/v1/workspaces/{id}/team",
    ),
    "team": _contract(
        parameters=[_parameter("member", "identifier", default=None),
                    _parameter("title", "string", default="", maxLength=180),
                    _parameter("body", "string", default="", maxLength=8000),
                    _model(), _settings()],
        model=True, allowed_models="configured",
        overrides=("model", "reasoning", "contextWindow", "maxOutput"),
        model_source="project-preferences",
        capabilities=("teamActions", "generationSettings"), members="project-roster",
        external=True, cost="possible", budget="one-per-send", recipient="member",
        selection="member-parameter", delegate="/api/v1/workspaces/{id}/team",
    ),
    "session.new": _contract(
        parameters=[_parameter("title", "string", default="新对话", maxLength=160)],
        capabilities=("sessions",), delegate="/api/v1/sessions",
    ),
    "session.resume": _contract(
        parameters=[_parameter("query", "string", default="", maxLength=4000)],
        capabilities=("sessions",),
    ),
    "session.tree": _contract(
        capabilities=("sessions",), handler="session", native=True,
        side_effects="local-read", event_kind="session",
    ),
    "session.clone": _contract(
        capabilities=("sessions",), handler="session", native=True, writes=True,
        side_effects="session-write", event_kind="session",
    ),
    "session.fork": _contract(
        parameters=[_parameter("entryId", "identifier", required=True)],
        capabilities=("sessions",), handler="session", native=True, writes=True,
        side_effects="session-write", event_kind="session",
    ),
    "session.compact": _contract(
        parameters=[_parameter("summary", "string", required=True, default="", maxLength=12000)],
        capabilities=("sessions",), handler="session", native=True, writes=True,
        side_effects="session-write", event_kind="session",
    ),
    "session.carry": _contract(
        parameters=[_parameter("summary", "string", required=True, default="", maxLength=12000)],
        capabilities=("sessions",),
    ),
    "session.organize": _contract(
        parameters=[_parameter("title", "string", required=True, maxLength=160)],
        capabilities=("sessions",),
    ),
    "session.usage": _contract(
        capabilities=("sessions", "contextUsage"), delegate="/api/v1/sessions/{sessionId}",
    ),
    "session.copy": _contract(capabilities=("sessions",)),
    "session.export": _contract(capabilities=("sessions",)),
    "settings": _contract(capabilities=("preferences",)),
    "appearance": _contract(capabilities=("preferences",)),
    "maintenance": _contract(capabilities=("setup",)),
    "help": _contract(),
    "feedback": _contract(
        parameters=[
            _parameter("title", "string", default="", maxLength=160),
            _parameter("steps", "string", default="", maxLength=2000),
            _parameter("actual", "string", default="", maxLength=2000),
            _parameter("expected", "string", default="", maxLength=2000),
            _parameter("kind", "string", default="bug", options=["bug", "idea"]),
            _parameter("category", "string", default="other"),
        ],
        capabilities=("feedback",), external=True,
        recipient="external", selection="approved-service",
        delegate="/api/v1/workspaces/{id}/feedback",
    ),
}


def _unavailable(key, features, has_session, has_materials):
    if key in {"sister", "task"} and "teamActions" not in features:
        return "teamActions"
    if key.startswith("read.") and "nativeReading" not in features:
        return "nativeReading"
    if key == "links" and "projectLinks" not in features:
        return "projectLinks"
    if key == "feedback" and "feedback" not in features:
        return "feedback"
    if (
        key.startswith("session.")
        and key not in ("session.new", "session.resume")
        and not has_session
    ):
        return "session"
    if key == "doc.verify" and not has_materials:
        return "materials"
    return None


def catalog(features, has_session, has_materials):
    result = []
    for line in _ACTIONS.splitlines():
        key, alias, zh, ja, en = line.split("|")
        row = deepcopy(_CONTRACTS[key])
        for parameter in row["parameters"]:
            parameter["descriptionKey"] = (
                f"actions.{key}.parameters.{parameter['name']}.description"
            )
        row.update(
            id=key,
            alias=alias,
            labels={"zh-CN": zh, "ja": ja, "en": en},
            effect=(
                "session" if key in SESSION_CHANGES
                else "read" if key in READ_ONLY
                else "open"
            ),
            unavailable=_unavailable(key, features, has_session, has_materials),
            guiPath="/" + alias,
        )
        result.append(row)
    return result


def contract(action):
    row = deepcopy(_CONTRACTS[action])
    for parameter in row["parameters"]:
        parameter["descriptionKey"] = (
            f"actions.{action}.parameters.{parameter['name']}.description"
        )
    row["guiPath"] = "/" + next(
        line.split("|")[1] for line in _ACTIONS.splitlines()
        if line.split("|")[0] == action
    )
    return row


def action_ids():
    return {line.split("|", 1)[0] for line in _ACTIONS.splitlines()}


assert set(_CONTRACTS) == action_ids(), "每个桌面动作都必须有完整契约"
