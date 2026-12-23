# 桌面动作契约 v1

`GET /api/v1/actions?workspaceId=…` 为每个动作返回稳定编号、三语标签和完整契约。旧字段 `id`、`alias`、`labels`、`effect`、`unavailable` 保持不变；新增字段只供新版工作台使用。

## 字段与执行边界

- `parameters` 是 typed payload 的参数卡定义。`type` 取值为 `string`、`integer`、`boolean`、`identifier`、`string[]`、`identifier[]`、`settings`；`default` 是预览中的规范化默认值，`options` 是封闭可选值，`descriptionKey` 由 GUI 本地化。
- `modelPolicy` 说明动作是否需要模型、模型来自项目偏好还是已确认计划，以及是否允许模型、推理、上下文窗口和输出上限覆盖。
- `permission` 列出服务能力、项目、材料和成员范围。动作服务只核对能力与项目归属；材料、成员和预算的最终权限仍由对应 v1 端点执行。
- `cost.kind=zero` 表示该动作不调用模型；`possible` 表示后续执行可能调用，`budgetSource` 指出预算来源。打开参数卡本身始终为零调用。
- `recipient` 区分本机、指定成员和外部服务。外部接收者不等于已获准发送。
- `guiPath` 是现有工作台入口键，与动作 alias 一致；不承诺 Electron 内部路由。
- `execution.mode=native` 由 `actions/preview` 和 `actions/execute` 实际处理；`mode=client` 只校验参数、返回执行计划并登记回执。`delegateRoute` 非空时指向现有 v1 入口，GUI 按该端点契约映射参数并完成专属确认；为空表示由工作台本地处理。不能把动作回执解释成外部写入已经完成。
- `recovery` 明确重复请求返回原回执、同号异内容冲突、未知回执先核对、revision 过期重新预览。任何 `unknown` 回执都不会自动重发。回执只保存编号、摘要、状态和无敏感内容的结果；引文或会话树文字不写入回执数据库。

旧客户端可继续发送顶层 `summary`、`quote`、`sourceIds`、`entryId`。未携带 `parameters` 的请求保持历史摘要算法；新请求把规范化参数和 `contractVersion` 纳入确认摘要。服务拒绝未知字段、原始命令和任意 Shell 参数。

## 已应用的委托参数

以下字段会进入实际业务路径，不只保留在动作回执中：

- `team` 的 `model` 与 `generationSettings` 绑定到指定成员及其任务卡。创建时显式指定的模型、推理、上下文窗口和输出上限会在后续任务投递中继续生效；未指定时使用项目角色偏好，不隐式切换模型。每次联系成员仍单独预览并确认。
- `research.graph` 的 `mode` 与 `outputLanguage` 进入研究运行限额和模型提示词。`standard` 使用单节点、精简复核的标准范围，`deep` 保留图研究默认值；标准模式固定使用标准范围，参数卡携带的深研默认值不会展开范围，显式扩大深度、节点或并行范围会被拒绝。输出语言适用于计划、成员任务、综合与最终报告，省略时保持原有语言语义。
- `read` / `read.*` 的 `readingId` 选择本项目内的领读，`nodeId` 指定图内节点，`focus` 进入该节点的研读提示，`lenses` 创建独立视角分支，`using` 带入已有阅读节点。材料授权、节点归属、版本检查和独立初读隔离仍由 reading-graph 端点执行。

## 完整示例：手动压缩上下文

下面的契约来自实际目录；请求和预览使用虚构编号。GUI 可用 `parameters` 生成摘要输入卡，用 `permission`、`cost` 和 `recipient` 显示权限与费用提示，再把 `confirmation` 原样交回执行端点。

```json
{
  "contract": {
    "contractVersion": 1,
    "parameters": [
      {
        "name": "summary",
        "type": "string",
        "required": true,
        "default": "",
        "options": null,
        "descriptionKey": "actions.session.compact.parameters.summary.description",
        "maxLength": 12000
      }
    ],
    "modelPolicy": {
      "requiresModel": false,
      "allowedModels": "none",
      "allowModelOverride": false,
      "allowReasoningOverride": false,
      "allowContextWindowOverride": false,
      "allowMaxOutputOverride": false,
      "source": "none"
    },
    "permission": {
      "capabilities": ["sessions"],
      "workspace": "required",
      "materials": "none",
      "members": "none",
      "external": false
    },
    "cost": {
      "kind": "zero",
      "modelCalls": 0,
      "budgetSource": "none",
      "mayIncurProviderFee": false
    },
    "recipient": {
      "kind": "local",
      "selection": "none"
    },
    "guiPath": "/compact",
    "execution": {
      "mode": "native",
      "preview": "/api/v1/actions/preview",
      "execute": "/api/v1/actions/execute",
      "handler": "session",
      "sideEffects": "session-write",
      "writes": true,
      "eventKind": "session",
      "delegateRoute": null
    },
    "recovery": {
      "duplicateRequest": "return-original-receipt",
      "sameIdDifferentContent": "conflict",
      "unknownReceipt": "inspect-before-manual-retry",
      "staleRevision": "refresh-and-preview",
      "confirmation": "digest-bound",
      "receiptRoute": "/api/v1/receipts/{requestId}"
    },
    "id": "session.compact",
    "alias": "compact",
    "labels": {
      "zh-CN": "手动压缩上下文",
      "ja": "コンテキストを要約",
      "en": "Compact context"
    },
    "effect": "session",
    "unavailable": null
  },
  "previewRequest": {
    "requestId": "request_compact_1",
    "workspaceId": "workspace_1",
    "action": "session.compact",
    "sessionId": "session_1",
    "ownerInstanceId": "owner_1",
    "revision": 7,
    "parameters": {
      "summary": "保留水灾与赈济结论。"
    }
  },
  "preview": {
    "calls": 0,
    "action": "session.compact",
    "title": "县志中的水灾",
    "requestId": "request_compact_1",
    "contractVersion": 1,
    "parameters": {
      "summary": "保留水灾与赈济结论。"
    },
    "executionPlan": {
      "mode": "native",
      "handler": "session",
      "steps": [
        "validate-session",
        "check-owner-and-revision",
        "apply-confirmed-change"
      ],
      "sideEffects": "session-write",
      "delegateRoute": null,
      "guiPath": "/compact"
    },
    "cost": {
      "kind": "zero",
      "modelCalls": 0,
      "budgetSource": "none",
      "mayIncurProviderFee": false
    },
    "permission": {
      "capabilities": ["sessions"],
      "workspace": "required",
      "materials": "none",
      "members": "none",
      "external": false
    },
    "recipient": {
      "kind": "local",
      "selection": "none"
    },
    "guiPath": "/compact",
    "confirmationDigest": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "confirmation": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
  }
}
```
