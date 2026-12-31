# Misaka Desktop 与 CLI 操作对照

按本仓的注册表核对了 34 个顶层命令，其中有 5 个随包扩展命令。下表另列 155 个命令操作与读法。交互终端有 43 个固定斜杠名称，另有参数变体和动态入口。桌面动作目录有 47 项，Skills 操作目录有 57 项。各入口含义有重叠，不能相加计算覆盖率。

在输入框中输入 `/` 查看可用动作，具体选项取决于本机服务版本、项目、文献和会话。“直达”表示有对应的用户操作。“局部”只支持列明的用途。“代理”表示由桌面或操作系统承担相近的功能。“待补”表示缺少对应功能。“受限”表示有意限制权限。本表按代码登记，实际通过的场景另看验收结果。

CLI 读取 cli/app.py 的实际解析器和 extensions.commands()。随包命令为 doctor、lcm、mcp、read、theme。按实际参数统计，skills 去重后有 57 项操作，web 有 20 项。LCM 按 14 个首层操作登记。设置中的“上下文与用量”读取 `/api/v1/lcm/operations` 的 25 个细分操作，包含只读和仅预览项。

`/api/v1/service-catalog` 分别登记 Web 的 20 项操作（9 项受限）和 MCP 的 13 项账户、工具与角色操作。Web 配置写入与 MCP 工具写入先预览再确认执行。结果未知时先回查，不自动重发。

## 顶层命令

| 入口 | 状态 | 工作台入口或相邻功能 | 说明 |
|---|---|---|---|
| `goal` | 局部 | `/research` | 持续目标面板可创建、授权、暂停、恢复、停止与核验，命令行可使用配对连接。 |
| `setup` | 局部 | `/settings` | 首次配置与项目设置。终端环境和网络设置分开处理。 |
| `update` | 代理 | `/doctor` | 检查桌面发行版本。不能更新用户的 CLI 源代码。 |
| `uninstall` | 代理 | `/doctor` | 由操作系统卸载程序，默认保留项目。桌面不提供 --full 清空资料。 |
| `chat` | 局部 | `/chat` | 模型、材料、技能与会话可选。未接管正在运行的外部终端。 |
| `panel` | 代理 | `/board` | 工作台组织项目与研究，无法操控终端窗格。 |
| `net-daemon`、`card-shell`、`ally-card`、`ally-bridge` | 受限 | — | 内部进程入口，工作台不直接启动。 |
| `allies` | 待补 | — | 未列出 CLI 的外部盟友及接单能力。 |
| `net` | 受限 | — | 外部终端状态与命令注入不纳入工作台。 |
| `init` | 代理 | `/project` | 工作台新建或连接项目，不自动初始化外部 Git。 |
| `create` | 直达 | `/create` | 在成员与协作中创建成员。 |
| `remove` | 受限 | `/create` | 不直接物理清除常驻成员资料。 |
| `dm` | 局部 | `/sister` | 项目内指名联系成员，正文与历史需确认，不继承 CLI 外部队列。 |
| `task` | 局部 | `/task` | 项目卡片、依赖、投递和复核，保留范围限制。 |
| `board` | 局部 | `/board`、`/task` | 研究任务板与项目待办，未接管外部 CLI 卡片。 |
| `research` | 局部 | `/research`、`/research deep`、`/research graph`、`/research status` | 常规研究、深度、并行与历史分开，执行权按当前研究核对。 |
| `usage` | 局部 | `/usage`、`/settings` | 查看所选会话的用量与请求回执，未覆盖完整跨会话 CLI 报表。 |
| `trace` | 局部 | `/settings` | 在“上下文与用量”查看所选会话的请求与检索记录。 |
| `web` | 局部 | `/mcp` | 只开放授权的连接与指定检索服务。 |
| `moa` | 局部 | `/moa` | 管理桌面账户中的原生模型组合，选择并映射到项目角色，生效前核对。 |
| `skills` | 局部 | `/skills`、`/skill` | 按项目安装、校验、启用与回退。分发和组织级功能见明细。 |
| `bundles` | 局部 | `/bundles` | 项目方法组合与 CLI 的角色文件分开保存。 |
| `doc` | 局部 | `/doc add`、`/doc list`、`/doc verify`、`/find` | 本地材料、检索和引文核对，保留选择的页段。 |
| `auth` | 局部 | `/model` | 连接状态与官方登录，拒绝输出凭据。 |
| `config` | 代理 | `/settings` | 应用与项目偏好，未开放任意项目脚本。 |
| `serve` | 代理 | — | 桌面管理自己的本机服务，独立浏览器需配对。 |
| `mcp` | 局部 | `/mcp` | 限已绑定连接与批准的工具。 |
| `lcm` | 局部 | `/settings`、`/usage`、`/compact` | 从设置进入“上下文与用量”。维护写入先预览再确认，手动压缩另有入口。 |
| `read` | 局部 | `/read` | 以所选材料和阅读分支为范围。 |
| `doctor` | 代理 | `/doctor` | 本机诊断，不直接代替 CLI 权限修复。 |
| `theme` | 直达 | `/theme` | 启用主题扩展后，在外观设置的主题工作室管理桌面主题。 |

## 子命令和操作

| 入口 | 状态 | 工作台入口或相邻功能 | 说明 |
|---|---|---|---|
| `theme`　`list` | 直达 | `/theme` | 查看内置、社区预设与本机自定义主题。 |
| `theme`　`import` | 直达 | `/theme` | 导入 Misaka JSON、DSH JSON 或 Ghostty 文件，可在保存前预览并修改标识和名称。 |
| `theme`　`export` | 直达 | `/theme` | 以 Misaka JSON 格式导出主题。 |
| `theme`　`delete` | 直达 | `/theme` | 只允许删除自定义主题。 |
| `setup`　`model`、`sisters`、`skills`、`documents`、`research`、`project` | 局部 | `/settings` | 可从各设置页进入。角色和材料管理范围见下文。 |
| `setup`　`environment` | 代理 | `/doctor` | 安装版内置运行环境，提供诊断。 |
| `setup`　`web` | 局部 | `/mcp` | 在资料连接中查看 Web 服务和账户，配置变更先预览再确认。 |
| `task`　`add`、`start` | 局部 | `/task` | 可指定成员和前置依赖，发送前预览。未覆盖 CLI 所有参数。 |
| `task`　`ID --delete` | 受限 | — | 保留历史记录。 |
| `net`　`status`、`panes`、`explain` | 待补 | — | 未展示外部守护进程和窗格。 |
| `net`　`read`、`send`、`close`、`stop`、`run-card` | 受限 | — | 不控制外部终端进程。 |
| `trace`　`last`、`show`、`analyze` | 局部 | `/settings` | 在“上下文与用量”选择当前项目的会话，打开“用量与 trace”。 |
| `research`　`verify` | 局部 | `/doc verify`、`/project` | 可核对原句或获准项目记录，不等于全部离线报告审查。 |
| `web`　`configure`、`status`、`set`、`unset`、`providers`、`setup`、`enable`、`disable`、`accounts`、`login`、`logout` | 局部 | `/mcp` | 本机读取不调用模型，配置写入逐次预览确认。设备登录限已接入的 xAI 通道。 |
| `web`　`browser-status`、`browser-providers`、`browser-setup`、`browser-install`、`browser-connect`、`browser-disconnect`、`gateway-login`、`gateway-logout`、`gateway-status` | 受限 | — | 不接管外部浏览器与网关会话。 |
| `moa`　`list`、`configure` | 局部 | `/moa` | 显示、编辑和设定默认组合，不会隐式执行模型请求。 |
| `moa`　`delete` | 受限 | — | 桌面不直接物理清除组合。 |
| `bundles`　`list`、`show`、`save`、`delete` | 局部 | `/bundles` | 工作台管理项目组合，角色目录及覆盖规则单独处理。 |
| `doc`　`add`、`list` | 直达 | `/doc add`、`/doc list` | 选择文件并浏览材料库。 |
| `doc`　`scan` | 局部 | `/mcp` | 显式选择和刷新文件夹，不默认扫描当前目录。 |
| `doc`　`find`、`verify` | 直达 | `/find`、`/doc verify` | 返回本机原文位置，核对引文仍需作者判断。 |
| `doc`　`tree` | 局部 | `/read` | 原文目录按文本层可用标题或首行。 |
| `auth`　`check` | 局部 | `/model` | 验证连接，凭据不出现在结果中。 |
| `auth`　`print-api-key`、`print-bearer-token` | 受限 | — | 桌面不导出密钥和访问令牌。 |
| `mcp`　`help` | 代理 | `/mcp` | 在连接界面查看支持的能力。 |
| `mcp`　`add`、`list`、`remove` | 局部 | `/mcp` | 按项目添加、选择和撤销账户。工具和角色授权单独管理，不运行任意外部命令。 |
| `mcp`　`login`、`logout` | 局部 | `/mcp` | 按适配的服务登录与断开，未覆盖通用 OAuth 参数。 |
| `read`　`open` | 局部 | `/read` | 从本地材料进入，远程 URL 需先通过批准的连接导入。 |
| `read`　`act` | 直达 | `/read` | 见以下八项。 |
| `read`　`fork`、`compare`、`reread`、`graph` | 局部 | `/read` | 已授权材料与阅读记录范围内的分支、对比和重读。 |
| `read`　`chat` | 待补 | `/read` | 普通对话不能替代 CLI 中持续运行的领读会话。 |
| `read act`　`overview`、`reconstruct`、`presuppose`、`transform`、`compare`、`translate`、`reread`、`generate` | 直达 | `/read overview`、`/read reconstruct`、`/read presuppose`、`/read transform`、`/read compare`、`/read translate`、`/read reread`、`/read generate` | 按所选读法进入共读，真实模型结果须另验。 |
| `lcm`　`help`、`status` | 局部 | `/settings`、`/usage` | 查看操作说明、诊断和会话用量。 |
| `lcm`　`doctor` | 局部 | `/settings` | 检查数据库、索引与保留状态。修复前预览并备份，清理还需启用 LCM_DOCTOR_CLEAN_APPLY_ENABLED。 |
| `lcm`　`rollups`、`assertions` | 局部 | `/settings` | 查看汇总状态，按会话重建时间汇总或分批重建断言。重建断言可能调用模型。 |
| `lcm`　`preset` | 局部 | `/settings` | 查看预设和建议，应用预设仅显示变更预览。 |
| `lcm`　`embed` | 局部 | `/settings` | 预热或分批回填向量，执行时可能调用模型。向云端发送原文需额外确认。 |
| `lcm`　`backup` | 直达 | `/settings` | 确认后为现有 LCM 数据库创建带时间戳的 SQLite 备份。恢复需停用 LCM 后手动操作。 |
| `lcm`　`repair` | 局部 | `/settings` | 预览本项目会话中需要标注的旧检查点摘要，确认后逐文件备份并修复。 |
| `lcm`　`rotate` | 局部 | `/settings` | 为所选会话创建滚动备份后推进生命周期边界，保留原始消息。 |
| `lcm`　`clear`、`import`、`externalize-backfill`、`state-embedding-backfill` | 受限 | — | 未开放清空缓存、导入和这两类维护脚本。 |
| `skills`　`list`、`pending`、`approve`、`reject`、`ledger`、`rollback`、`usage`、`audit`、`setup` | 局部 | `/skills` | 查看、审核、版本与使用记录仅限工作台项目。 |
| `skills`　`hub-browse`、`hub-inspect`、`hub-install`、`hub-installed`、`hub-search`、`hub-uninstall`、`hub-update`、`hub-update-check` | 局部 | `/skills` | 精选方法和可审查的 GitHub 方法，未涵盖所有 CLI 仓库。 |
| `skills`　`scan`、`mode`、`adopt`、`pin`、`unpin`、`archive`、`restore`、`optional-list`、`optional-restore` | 局部 | `/skills` | 服务层已接入；变更先预览确认，归档与恢复保留原字节和回执。 |
| `skills`　`sync-on`、`sync-off`、`sync-device`、`sync-pull`、`sync-push`、`sync-status`、`org-clear`、`org-propose`、`org-pull` | 局部 | `/skills` | 设备与组织范围在预览中明示；远端操作需确认精确来源，未知结果不重放。 |
| `skills`　`curator-status`、`curator-run`、`curator-pause`、`curator-resume`、`generation-activate`、`generation-status` | 局部 | `/skills` | 整理与批次激活复用 core 状态、备份和 writer generation；模型辅助整理默认关闭。 |
| `skills`　`backup`、`backups`、`restore-backup`、`hub-snapshot-export`、`hub-snapshot-import` | 局部 | `/skills` | 备份、快照与恢复复用现有角色存储和事务，不另建技能数据库。 |
| `skills`　`tap-add`、`tap-list`、`tap-remove`、`bundled-diff`、`bundled-modified`、`bundled-opt-in`、`bundled-opt-out`、`bundled-remove`、`bundled-reset`、`bundled-sync` | 局部 | `/skills` | 第三方来源与随包文件变更先预览；服务不接受任意目录或脚本执行。 |
| `skills`　`hub-publish` | 受限 | — | 不发布第三方代码或替作者公开投稿。 |

## 交互式斜杠命令

| 入口 | 状态 | 工作台入口或相邻功能 | 说明 |
|---|---|---|---|
| `/theme-packs` | 直达 | `/theme` | 在主题工作室查看桌面预设和已保存的自定义主题。 |
| `/goal` | 局部 | `/research` | 持续目标面板与终端连接同一本机服务，按项目和版本控制目标。 |
| `/settings` | 直达 | `/settings` | 设置中心。 |
| `/model` | 直达 | `/model` | 选择模型和服务。 |
| `/tree` | 局部 | `/tree` | 读取当前会话树，切换与另开分支需区分。 |
| `/thinking` | 直达 | `/thinking` | 按已声明能力选择窗口与推理档位。 |
| `/scoped-models` | 待补 | — | 尚无终端快捷轮换分组。 |
| `/export` | 局部 | `/export` | 按可见内容导出，保留隐私限制。 |
| `/import` | 局部 | `/doctor` | 历史副本只读，不恢复原执行权。 |
| `/share` | 受限 | — | 未开放公开分享会话。反馈走单独预览。 |
| `/copy` | 直达 | `/copy` | 复制末次可见回答。 |
| `/name` | 直达 | `/name` | 修改会话显示名。 |
| `/session` | 局部 | `/usage` | 显示当前会话用量。 |
| `/hotkeys` | 局部 | `/settings` | 桌面键位适用范围与终端不同。 |
| `/fork`、`/clone` | 直达 | `/fork`、`/clone` | 先预览分支或副本。 |
| `/trust` | 代理 | `/project` | 逐项目和材料授权，不扩大为终端目录信任。 |
| `/login`、`/logout` | 局部 | `/model` | 仅支持已接入服务的登录与移除。 |
| `/new`、`/resume` | 直达 | `/new`、`/resume` | 新开会话或从历史中查找。 |
| `/compact` | 直达 | `/compact` | 作者检查摘要后写入原生会话压缩记录。 |
| `/reload` | 待补 | — | 刷新窗口不能等同重载所有终端资源。 |
| `/quit` | 代理 | — | 系统退出前检查运行中的任务。 |
| `/clear` | 受限 | — | 保留原始记录。 |
| `/board` | 局部 | `/board` | 打开项目和待办。 |
| `/debug` | 受限 | `/doctor` | 仅可导出脱敏诊断。 |
| `/new --carry` | 局部 | `/new --carry` | 携带本机可见摘要新开会话，不复制整个上下文引擎。 |
| `/sister` | 局部 | `/sister`、`/create` | 可选成员并发送问题，不切换 CLI 身份。 |
| `/create` | 直达 | `/create` | 新增协作者。 |
| `/remove` | 受限 | `/create` | 不直接物理清除常驻成员资料。 |
| `/research` | 局部 | `/research`、`/research deep`、`/research graph` | 先核对计划、材料与预算。 |
| `/skill` | 局部 | `/skill` | 只选已启用方法，不执行旧技能目录里的脚本。 |
| `/reload-skills` | 待补 | — | 工作台扫描技能不会重载终端会话命令。 |
| `/skill-mode` | 局部 | `/skills` | 在技能操作目录中查看写入策略，预览并确认后可切换 off、forbid、ask、allow。 |
| `/learn`、`/refine` | 局部 | `/skills` | 可提炼私人方法，未接入终端自动学习机制。 |
| `/agents`、`/commit` | 受限 | — | 不执行通用子进程与版本提交。 |
| `/read` | 局部 | `/read` | 取决于本机服务的阅读能力。 |
| `/llama` | 待补 | `/model` | 可配置本机模型，但未接管下载和路由。 |
| `/mcp` | 局部 | `/mcp` | 只开放已支持的连接与动作。 |
| `/lcm`、`/lcm-settings` | 局部 | `/settings`、`/usage` | 在“上下文与用量”查看会话记录、维护 LCM 或配置自动召回。召回偏好影响全局，启用时会探测嵌入服务。 |

固定名称按来源追踪，含调试命令及带参数变体。

- 内置　`/clone`、`/compact`、`/copy`、`/export`、`/fork`、`/hotkeys`、`/import`、`/login`、`/logout`、`/model`、`/name`、`/new`、`/quit`、`/reload`、`/resume`、`/scoped-models`、`/session`、`/settings`、`/share`、`/thinking`、`/tree`、`/trust`
- 本地　`/board`、`/clear`
- 直接分派　`/debug`、`/new --carry`
- 核心　`/agents`、`/commit`、`/create`、`/learn`、`/refine`、`/reload-skills`、`/remove`、`/research`、`/sister`、`/skill`、`/skill-mode`
- 随包扩展　`/goal`、`/lcm`、`/lcm-settings`、`/llama`、`/mcp`、`/read`、`/theme-packs`

## 动态名称来源

| 入口 | 状态 | 工作台入口或相邻功能 | 说明 |
|---|---|---|---|
| `技能`、`方法组合` | 局部 | `/skill`、`/bundles` | 按本项目已安装且获准的方法解析。名称随用户安装变化。 |
| `提示模板` | 待补 | — | 不扫描用户私有提示文件。内置读法不能等同动态模板。 |
| `会话扩展` | 受限 | `/mcp` | 使用已绑定工具，不装入任意会话代码。 |

## 服务操作编号

以下编号取自服务目录。编号变化时需要复核上表中的入口、权限与支持状态。

- LCM　`lcm.assertions.rebuild`、`lcm.backup`、`lcm.doctor`、`lcm.doctor.clean`、`lcm.doctor.clean-lifecycle`、`lcm.doctor.clean-lifecycle.apply`、`lcm.doctor.clean.apply`、`lcm.doctor.repair`、`lcm.doctor.repair.apply`、`lcm.doctor.repair.schema-stamp`、`lcm.doctor.repair.schema-stamp.apply`、`lcm.doctor.retention`、`lcm.doctor.source`、`lcm.doctor.source.apply`、`lcm.embed.backfill`、`lcm.embed.warmup`、`lcm.preset.apply`、`lcm.preset.show`、`lcm.preset.suggest`、`lcm.recall.configure`、`lcm.recall.get`、`lcm.repair`、`lcm.rollups.rebuild`、`lcm.rollups.status`、`lcm.rotate`
- MCP　`mcp.accounts.add`、`mcp.accounts.list`、`mcp.accounts.reconnect`、`mcp.accounts.revoke`、`mcp.accounts.select`、`mcp.roles.grant`、`mcp.roles.revoke`、`mcp.tools.confirm`、`mcp.tools.import`、`mcp.tools.lookup`、`mcp.tools.preview`、`mcp.tools.reconcile`、`mcp.tools.search`

## 参数与差异

下列选项由相应解析器识别。内部引擎的开关不能直接作为顶层命令使用，工作台也不解析任意命令行。未列自由文本、用户提供的第三方参数及 LCM 内部维护脚本参数。

- 模型、推理强度、输入材料、会话续接和研究预算由工作台明确选择。一次性覆盖不能改变已批准工作。
- 并行研究使用独立预览。已有计划的节点限额变更、分支重开和审批选项不能从新建入口推断。
- CLI 项目只按本次交接授权运行。不能通过原始参数透传进程、文件、密钥、外部工具或其他项目权限。

| 解析位置 | 选项 |
|---|---|
| 全局 | `--offline`、`--version/-V` |
| ally-card | `--consult`、`--say-file` |
| auth | `--credentials`、`--help`、`--json`、`--min-expiry`、`--model`、`--no-refresh`、`--provider`、`-h` |
| bundles | `--as`、`--description`、`--dir`、`--instruction`、`--overwrite` |
| card-shell | `--consult`、`--resume`、`--say-file` |
| chat | `--as`、`--attach`、`--catalog`、`--diagnostics`、`--expect-session-id`、`--model`、`--pick`、`--read-only`、`--research-reopen`、`--session`、`-c/--continue`、`-s/--skills` |
| config | `--approve`、`--help`、`--local`、`--no-approve`、`-a`、`-h`、`-l`、`-na` |
| create | `--desc`、`--model`、`--thinking` |
| dm | `--from`、`--generation`、`--model`、`--summary`、`--task-id`、`--timeout`、`--wait-message` |
| doc | `--doc`、`--no-tree`、`--page` |
| doctor | `--cwd`、`--fix-permissions`、`--json`、`--no-uac`、`--online`、`--target` |
| lcm | `--apply`、`--asset-root`、`--database`、`--db`、`--help`、`--hermes-home`、`--ledger`、`--manifest`、`--summary`、`--target-db`、`-h` |
| mcp | `--as`、`--bearer-token-env-var`、`--cwd`、`--description`、`--env`、`--exposure`、`--global`、`--header`、`--json`、`--local`、`--oauth-callback-port`、`--oauth-client-id`、`--oauth-client-name`、`--oauth-client-secret`、`--timeout`、`--url`、`-g`、`-l` |
| net read | `--lines` |
| net send | `--no-enter` |
| panel | `--diagnostics` |
| read act | `--context=continue,independent,compare,reread`、`--focus`、`--json`、`--lens`、`--model`、`--node`、`--question`、`--runs-dir`、`--workspace` |
| read chat | `--json`、`--model`、`--runs-dir`、`--workspace` |
| read compare | `--json`、`--model`、`--question`、`--runs-dir`、`--workspace` |
| read fork | `--action=overview,reconstruct,presuppose,transform,compare,translate,reread,generate`、`--json`、`--lens`、`--model`、`--node`、`--question`、`--runs-dir`、`--workspace` |
| read graph | `--json`、`--model`、`--runs-dir`、`--workspace` |
| read open | `--intent`、`--json`、`--model`、`--question`、`--runs-dir`、`--workspace` |
| read reread | `--focus`、`--json`、`--model`、`--node`、`--runs-dir`、`--using`、`--workspace` |
| remove | `--yes` |
| research | `--choice=deep,finish`、`--depth`、`--desk`、`--diagnostics`、`--followups`、`--from-run`、`--json`、`--limits`、`--max-nodes`、`--mode=standard,deep`、`--node`、`--parallel`、`--request-id`、`--resume`、`--revisions`、`--runner-key`、`--sister-parallel`、`--stop`、`--tell`、`--to` |
| research --desk | `--auto-plan`、`--deep`、`--desk`、`--json`、`--native`、`--request-id`、`--resume`、`--stop` |
| serve | `--desktop`、`--host=127.0.0.1`、`--port`、`--ui-dir` |
| setup | `--full` |
| skills | `--as`、`--bundled-dir`、`--category`、`--consolidate`、`--dir`、`--dry-run`、`--expected-digest`、`--force`、`--optional-dir`、`--repo`、`--restore`、`--source` |
| task | `--body`、`--body-file`、`--delete`、`--model`、`--needs`、`--priority`、`--reviewer`、`--to` |
| theme import | `--id`、`--label` |
| trace analyze | `--by=card,phase,context`、`--csv`、`--json` |
| trace last | `--prefix` |
| trace show | `--json`、`--prefix` |
| uninstall | `--data`、`--dry-run`、`--full`、`--yes` |
| update | `--apply` |
| usage | `--limit`、`--run` |
| web | `--capability=search,extract,both`、`--extension`、`--install`、`--login`、`--profile`、`--tier=auto,free,paid`、`--yes` |
| 引擎参数 | `--agents`、`--api-key`、`--append-system-prompt`、`--approve`、`--continue`、`--exclude-tools`、`--export`、`--extension`、`--fork`、`--help`、`--list-models`、`--mode=json,text`、`--model`、`--models`、`--name`、`--no-approve`、`--no-builtin-tools`、`--no-context-files`、`--no-extensions`、`--no-mcp`、`--no-prompt-templates`、`--no-session`、`--no-themes`、`--no-tools`、`--offline`、`--print`、`--prompt-template`、`--provider`、`--resume`、`--session`、`--session-dir`、`--session-id`、`--system-prompt`、`--theme`、`--thinking`、`--tools`、`--use-theme`、`--verbose`、`--version`、`-a`、`-c`、`-e`、`-h`、`-n`、`-na`、`-nbt`、`-nc`、`-ne`、`-np`、`-nt`、`-p`、`-r`、`-t`、`-v`、`-xt` |

## 桌面动作目录

记录动作编号、输入框入口、工作台路径及目录声明的第一步。完整 typed 参数、模型、权限、费用、接收者、执行与恢复字段由 `/api/v1/actions` 返回；打开功能后仍需按各自规则确认发送和写入。契约示例见 [动作契约](action-contracts.md)。

| 动作 ID | 调用 | 名称 | 参数 | 模型 | 费用 | 接收者 | 工作台路径 | 第一步 |
|---|---|---|---|---|---|---|---|---|
| `appearance` | `/theme` | 外观与背景 | — | 不需要 | 零调用 | local | `/theme` | 打开或选择 |
| `board` | `/board` | 项目与待办 | — | 不需要 | 零调用 | local | `/board` | 打开或选择 |
| `bundles` | `/bundles` | 方法组合 | `bundleId` | 不需要 | 零调用 | local | `/bundles` | 打开或选择 |
| `chat` | `/chat` | 对话 | `text`、`sourceIds`、`model`、`generationSettings`、`expectedProvider`、`expectedModel` | 需要 | 可能调用 | external | `/chat` | 打开或选择 |
| `connections` | `/mcp` | 资料连接与工具 | `connectionId` | 不需要 | 零调用 | external | `/mcp` | 打开或选择 |
| `doc.add` | `/doc add` | 导入文献 | — | 不需要 | 零调用 | local | `/doc add` | 打开或选择 |
| `doc.list` | `/doc list` | 材料库 | — | 不需要 | 零调用 | local | `/doc list` | 打开或选择 |
| `doc.verify` | `/doc verify` | 逐字核对引文 | `sourceIds`、`quote` | 不需要 | 零调用 | local | `/doc verify` | 本机读取 |
| `extract` | `/find` | 本地检索 | `text`、`sourceIds` | 不需要 | 零调用 | local | `/find` | 打开或选择 |
| `feedback` | `/feedback` | 反馈与建议 | `title`、`steps`、`actual`、`expected`、`kind`、`category` | 不需要 | 零调用 | external | `/feedback` | 打开或选择 |
| `help` | `/help` | 互动教程 | — | 不需要 | 零调用 | local | `/help` | 打开或选择 |
| `links` | `/project` | 连接已有 CLI 项目 | `directoryGrant` | 不需要 | 零调用 | local | `/project` | 打开或选择 |
| `maintenance` | `/doctor` | 诊断与更新 | — | 不需要 | 零调用 | local | `/doctor` | 打开或选择 |
| `market` | `/skills` | 插件市场 | `query` | 不需要 | 零调用 | external | `/skills` | 打开或选择 |
| `model.presets` | `/moa` | 多模型协作预设 | `presetId` | 不需要 | 零调用 | local | `/moa` | 打开或选择 |
| `models` | `/model` | 模型与服务 | `model` | 不需要 | 零调用 | local | `/model` | 打开或选择 |
| `read` | `/read` | 原文与共读 | `sourceIds`、`question`、`readingId`、`nodeId`、`focus`、`lenses`、`using`、`limit`、`model` | 需要 | 可能调用 | external | `/read` | 打开或选择 |
| `read.compare` | `/read compare` | 比较文献与阅读分支 | `sourceIds`、`question`、`readingId`、`nodeId`、`focus`、`lenses`、`using`、`limit`、`model` | 需要 | 可能调用 | external | `/read compare` | 打开或选择 |
| `read.generate` | `/read generate` | 继续提问 | `sourceIds`、`question`、`readingId`、`nodeId`、`focus`、`lenses`、`using`、`limit`、`model` | 需要 | 可能调用 | external | `/read generate` | 打开或选择 |
| `read.overview` | `/read overview` | 快速了解 | `sourceIds`、`question`、`readingId`、`nodeId`、`focus`、`lenses`、`using`、`limit`、`model` | 需要 | 可能调用 | external | `/read overview` | 打开或选择 |
| `read.presuppose` | `/read presuppose` | 追问前提 | `sourceIds`、`question`、`readingId`、`nodeId`、`focus`、`lenses`、`using`、`limit`、`model` | 需要 | 可能调用 | external | `/read presuppose` | 打开或选择 |
| `read.reconstruct` | `/read reconstruct` | 梳理论证 | `sourceIds`、`question`、`readingId`、`nodeId`、`focus`、`lenses`、`using`、`limit`、`model` | 需要 | 可能调用 | external | `/read reconstruct` | 打开或选择 |
| `read.reread` | `/read reread` | 重读 | `sourceIds`、`question`、`readingId`、`nodeId`、`focus`、`lenses`、`using`、`limit`、`model` | 需要 | 可能调用 | external | `/read reread` | 打开或选择 |
| `read.transform` | `/read transform` | 换角度 | `sourceIds`、`question`、`readingId`、`nodeId`、`focus`、`lenses`、`using`、`limit`、`model` | 需要 | 可能调用 | external | `/read transform` | 打开或选择 |
| `read.translate` | `/read translate` | 理论转译 | `sourceIds`、`question`、`readingId`、`nodeId`、`focus`、`lenses`、`using`、`limit`、`model` | 需要 | 可能调用 | external | `/read translate` | 打开或选择 |
| `research` | `/research` | 新建研究 | `question`、`sourceIds`、`maxCalls`、`maxNodes`、`maxDepth`、`parallel`、`sisterParallel`、`outputLanguage` | 需要 | 可能调用 | external | `/research` | 打开或选择 |
| `research.deep` | `/research deep` | 深度研究 | `question`、`sourceIds`、`maxCalls`、`maxNodes`、`maxDepth`、`parallel`、`sisterParallel`、`outputLanguage` | 需要 | 可能调用 | external | `/research deep` | 打开或选择 |
| `research.graph` | `/research graph` | 多分支研究与并行复核 | `question`、`sourceIds`、`maxCalls`、`maxNodes`、`maxDepth`、`parallel`、`sisterParallel`、`outputLanguage`、`mode` | 需要 | 可能调用 | external | `/research graph` | 打开或选择 |
| `research.history` | `/research status` | 研究进度与历史 | `runId` | 不需要 | 零调用 | local | `/research status` | 打开或选择 |
| `search.all` | `/search` | 跨项目搜索 | `term` | 不需要 | 零调用 | local | `/search` | 打开或选择 |
| `session.carry` | `/new --carry` | 带摘要新开对话 | `summary` | 不需要 | 零调用 | local | `/new --carry` | 打开或选择 |
| `session.clone` | `/clone` | 复制整段对话 | — | 不需要 | 零调用 | local | `/clone` | 会话操作 |
| `session.compact` | `/compact` | 手动压缩上下文 | `summary` | 不需要 | 零调用 | local | `/compact` | 会话操作 |
| `session.copy` | `/copy` | 复制最后回复 | — | 不需要 | 零调用 | local | `/copy` | 打开或选择 |
| `session.export` | `/export` | 导出对话 | — | 不需要 | 零调用 | local | `/export` | 打开或选择 |
| `session.fork` | `/fork` | 从一轮对话分支 | `entryId` | 不需要 | 零调用 | local | `/fork` | 会话操作 |
| `session.new` | `/new` | 新对话 | `title` | 不需要 | 零调用 | local | `/new` | 打开或选择 |
| `session.organize` | `/name` | 整理对话与摘要 | `title` | 不需要 | 零调用 | local | `/name` | 打开或选择 |
| `session.resume` | `/resume` | 查找对话 | `query` | 不需要 | 零调用 | local | `/resume` | 打开或选择 |
| `session.tree` | `/tree` | 原生会话树 | — | 不需要 | 零调用 | local | `/tree` | 本机读取 |
| `session.usage` | `/usage` | 上下文与用量 | — | 不需要 | 零调用 | local | `/usage` | 打开或选择 |
| `settings` | `/settings` | 设置 | — | 不需要 | 零调用 | local | `/settings` | 打开或选择 |
| `sister` | `/sister` | 联系成员 | `member`、`text`、`taskId`、`carry` | 需要 | 可能调用 | member | `/sister` | 打开或选择 |
| `skill` | `/skill` | 使用研究方法 | `methodId` | 不需要 | 零调用 | local | `/skill` | 打开或选择 |
| `task` | `/task` | 项目任务板 | `taskId` | 不需要 | 零调用 | local | `/task` | 打开或选择 |
| `team` | `/create` | 成员与协作 | `member`、`title`、`body`、`model`、`generationSettings` | 需要 | 可能调用 | member | `/create` | 打开或选择 |
| `thinking` | `/thinking` | 推理强度与窗口 | `generationSettings` | 不需要 | 零调用 | local | `/thinking` | 打开或选择 |

## Skills 操作目录

目录与 CLI 的 57 个 Skills 操作逐一核对。参数列中的“必填”属于服务 API，CLI 自有参数仍以帮助为准。所有变更都先预览再确认执行，回执按请求编号幂等；未知结果只登记，不自动重放。

| 操作 | 参数 | 权限 | 费用 | 接收者 | GUI 路径 | 执行模式 | 恢复规则 | 支持状态 |
|---|---|---|---|---|---|---|---|---|
| `adopt` | `name（必填）` | local.read、local.write | 无 | local | `/skills` | 预览→确认→执行 | usage-state-reversible | 已支持 |
| `approve` | `name（必填）` | local.read、local.write | 无 | local | `/skills` | 预览→确认→执行 | ledger-rollback | 已支持 |
| `archive` | `name（必填）` | local.read、local.write | 无 | local | `/skills` | 预览→确认→执行 | archive-restore | 已支持 |
| `audit` | `name（必填）` | local.read | 无 | local | `/skills` | 只读 | none | 已支持 |
| `backup` | `reason`、`protect_ids` | local.read、local.write | 无 | local | `/skills` | 预览→确认→执行 | backup-restore | 已支持 |
| `backups` | — | local.read | 无 | local | `/skills` | 只读 | none | 已支持 |
| `bundled-diff` | `name（必填）` | local.read | 无 | local | `/skills` | 只读 | none | 已支持 |
| `bundled-modified` | — | local.read | 无 | local | `/skills` | 只读 | none | 已支持 |
| `bundled-opt-in` | — | local.read、local.write | 无 | local | `/skills` | 预览→确认→执行 | configuration-reversible | 已支持 |
| `bundled-opt-out` | — | local.read、local.write | 无 | local | `/skills` | 预览→确认→执行 | configuration-reversible | 已支持 |
| `bundled-remove` | `dry_run` | local.read、local.write | 无 | local | `/skills` | 预览→确认→执行 | ledger-rollback | 已支持 |
| `bundled-reset` | `name（必填）`、`restore` | local.read、local.write | 无 | local | `/skills` | 预览→确认→执行 | ledger-rollback | 已支持 |
| `bundled-sync` | — | local.read、local.write | 无 | local | `/skills` | 预览→确认→执行 | ledger-rollback | 已支持 |
| `curator-pause` | — | local.read、local.write | 无 | local | `/skills` | 预览→确认→执行 | configuration-reversible | 已支持 |
| `curator-resume` | — | local.read、local.write | 无 | local | `/skills` | 预览→确认→执行 | configuration-reversible | 已支持 |
| `curator-run` | `dry_run`、`consolidate` | local.read、local.write | 模型可选、计费=provider | role-skills | `/skills` | 预览→确认→执行 | backup-restore | 已支持 |
| `curator-status` | — | local.read | 无 | local | `/skills` | 只读 | none | 已支持 |
| `generation-activate` | `expected_digest（必填）` | local.read、local.write | 无 | role-skills | `/skills` | 预览→确认→执行 | ledger-rollback | 已支持 |
| `generation-status` | — | local.read | 无 | local | `/skills` | 只读 | none | 已支持 |
| `hub-browse` | — | local.read | 无 | local | `/skills` | 只读 | none | 局部支持：桌面浏览只读本机市场缓存；自动刷新沿用现有 market 缓存策略。 |
| `hub-inspect` | `name`、`location` | local.read | 网络读取 | selected-market-sources | `/skills` | 只读 | none | 已支持 |
| `hub-install` | `name（必填）`、`version`、`category`、`force`、`source` | local.read、local.write、network.read | 网络读取 | role-skills | `/skills` | 预览→确认→执行 | ledger-rollback | 已支持 |
| `hub-installed` | — | local.read | 无 | local | `/skills` | 只读 | none | 已支持 |
| `hub-publish` | `name（必填）`、`repo（必填）` | local.read、local.write、network.read、network.write | 网络写入、计费=remote | github-public | `/skills` | 预览→确认→执行 | remote-manual | 受限：服务不执行第三方代码，也不替作者公开投稿；仅保留 CLI 的受限登记。 |
| `hub-search` | `query（必填）`、`online` | local.read | 网络读取 | selected-market-sources | `/skills` | 只读 | none | 已支持 |
| `hub-snapshot-export` | — | local.read | 无 | local | `/skills` | 只读 | none | 已支持 |
| `hub-snapshot-import` | `snapshot（必填）`、`force` | local.read、local.write、network.read | 网络读取 | role-skills | `/skills` | 预览→确认→执行 | ledger-rollback | 已支持 |
| `hub-uninstall` | `name（必填）` | local.read、local.write | 无 | local | `/skills` | 预览→确认→执行 | ledger-rollback | 已支持 |
| `hub-update` | `name（必填）`、`force`、`source` | local.read、local.write、network.read | 网络读取 | role-skills | `/skills` | 预览→确认→执行 | ledger-rollback | 已支持 |
| `hub-update-check` | `source` | local.read、network.read | 网络读取 | selected-market-sources | `/skills` | 只读 | none | 已支持 |
| `ledger` | — | local.read | 无 | local | `/skills` | 只读 | none | 已支持 |
| `list` | — | local.read | 无 | local | `/skills` | 只读 | none | 已支持 |
| `mode` | `name=off|forbid|ask|allow` | local.read、local.write | 无 | local | `/settings` | 只读或预览→确认→执行 | configuration-reversible | 已支持 |
| `optional-list` | — | local.read | 无 | local | `/skills` | 只读 | none | 已支持 |
| `optional-restore` | `name（必填）`、`restore` | local.read、local.write | 无 | local | `/skills` | 预览→确认→执行 | ledger-rollback | 已支持 |
| `org-clear` | — | local.read、local.write | 无 | role-skills | `/skills` | 预览→确认→执行 | configuration-reversible | 已支持 |
| `org-propose` | `name（必填）`、`remote_origin` | local.read、local.write、network.read、network.write | 网络写入、计费=remote | configured-organization | `/skills` | 预览→确认→执行 | remote-reconciliation | 已支持 |
| `org-pull` | `remote_origin` | local.read、local.write、network.read | 网络读取 | configured-organization | `/skills` | 预览→确认→执行 | ledger-rollback | 已支持 |
| `pending` | — | local.read | 无 | local | `/skills` | 只读 | none | 已支持 |
| `pin` | `name（必填）` | local.read、local.write | 无 | local | `/skills` | 预览→确认→执行 | usage-state-reversible | 已支持 |
| `reject` | `name（必填）` | local.read、local.write | 无 | local | `/skills` | 预览→确认→执行 | pending-record | 已支持 |
| `restore` | `name（必填）` | local.read、local.write | 无 | local | `/skills` | 预览→确认→执行 | archive-restore | 已支持 |
| `restore-backup` | `name（必填）` | local.read、local.write | 无 | local | `/skills` | 预览→确认→执行 | backup-restore | 已支持 |
| `rollback` | `name（必填）` | local.read、local.write | 无 | local | `/skills` | 预览→确认→执行 | ledger-rollback | 已支持 |
| `scan` | — | local.read | 无 | local | `/skills` | 只读 | none | 已支持 |
| `setup` | `name（必填）` | local.read | 无 | local | `/skills` | 只读 | none | 局部支持：服务只读检查依赖与凭据状态，不收集密钥或运行安装脚本。 |
| `sync-device` | `name（必填）` | local.read、local.write | 无 | configured-sync-service | `/skills` | 预览→确认→执行 | configuration-reversible | 已支持 |
| `sync-off` | `name（必填）` | local.read、local.write | 无 | local | `/skills` | 预览→确认→执行 | usage-state-reversible | 已支持 |
| `sync-on` | `name（必填）` | local.read、local.write | 无 | local | `/skills` | 预览→确认→执行 | usage-state-reversible | 已支持 |
| `sync-pull` | `remote_origin` | local.read、local.write、network.read | 网络读取 | configured-sync-service | `/skills` | 预览→确认→执行 | ledger-rollback | 已支持 |
| `sync-push` | `remote_origin` | local.read、local.write、network.read、network.write | 网络写入、计费=remote | configured-sync-service | `/skills` | 预览→确认→执行 | remote-reconciliation | 已支持 |
| `sync-status` | — | local.read | 无 | local | `/skills` | 只读 | none | 已支持 |
| `tap-add` | `name（必填）`、`category` | local.read、local.write | 无 | role-skills | `/skills` | 预览→确认→执行 | ledger-rollback | 已支持 |
| `tap-list` | — | local.read | 无 | local | `/skills` | 只读 | none | 已支持 |
| `tap-remove` | `name（必填）` | local.read、local.write | 无 | local | `/skills` | 预览→确认→执行 | ledger-rollback | 已支持 |
| `unpin` | `name（必填）` | local.read、local.write | 无 | local | `/skills` | 预览→确认→执行 | usage-state-reversible | 已支持 |
| `usage` | — | local.read | 无 | local | `/skills` | 只读 | none | 已支持 |

## 复核

在 Agent 仓库中运行 `python scripts/check_desktop_actions.py --check`。检查读取 CLI、随包注册代码和桌面服务动作目录，不运行用户命令。新增入口需要先在脚本中明确归类。审查差异后用 `--write` 重建本表，再核对 GUI 处理函数和实际界面测试。
