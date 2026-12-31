"""Extract the shipped CLI and desktop grammar without starting a session or reading user projects."""

from __future__ import annotations

import argparse
import ast
import difflib
import re
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "misaka"
DOC = ROOT / "docs" / "desktop" / "cli-coverage.md"


def syntax(name):
    return ast.parse((PACKAGE / name).read_text(encoding="utf-8"))


def option_strings(tree):
    return {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and re.fullmatch(r"--?[a-zA-Z][-\w]*", node.value)
    }


def alternatives(tree, lhs):
    """Command words parsed manually outside argparse."""
    words = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Compare) or ast.unparse(node.left) != lhs:
            continue
        for value in ast.walk(node.comparators[0]):
            if (
                isinstance(value, ast.Constant)
                and isinstance(value.value, str)
                and re.fullmatch(r"[a-z][\w-]*", value.value)
            ):
                words.add(value.value)
    return words


def function(tree, name):
    return next(
        node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == name
    )


def registered_commands():
    buckets = defaultdict(set)
    for folder in ("core", "extensions"):
        for source in (PACKAGE / folder).rglob("*.py"):
            if set(source.relative_to(PACKAGE).parts) & {"vendor", "tests", "assets"}:
                continue
            text = source.read_text(encoding="utf-8")
            if "CoreCommand" not in text and "registerCommand" not in text:
                continue
            for call in ast.walk(ast.parse(text)):
                if not isinstance(call, ast.Call):
                    continue
                factory = ast.unparse(call.func).split(".")[-1]
                if factory not in {"CoreCommand", "registerCommand"}:
                    continue
                arg = (
                    call.args[0]
                    if call.args
                    else next(k.value for k in call.keywords if k.arg == "name")
                )
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    buckets["核心" if factory == "CoreCommand" else "随包扩展"].add(
                        arg.value
                    )
                    continue
                if (
                    source.relative_to(PACKAGE).as_posix()
                    != "core/skills/wiring/skills.py"
                    or ast.unparse(arg) != "key[1:]"
                ):
                    raise ValueError(
                        "未登记的动态命令 " + str(source.relative_to(PACKAGE))
                    )
                # Distinguish dynamic skills from role bundles even when their aliases collide.
                handler = ast.unparse(call.args[2])
                buckets["动态"].add(
                    {"invoke": "技能", "invoke_bundle": "方法组合"}[handler]
                )
    tree = syntax("modes/interactive/interactive_mode.py")
    for node in ast.walk(tree):
        if isinstance(node, ast.comprehension):
            src = ast.unparse(node.iter)
            if src == "self.session.promptTemplates":
                buckets["动态"].add("提示模板")
            if src == "self.session.extensionRunner.getRegisteredCommands()":
                buckets["动态"].add("会话扩展")
        if isinstance(node, ast.Compare) and ast.unparse(node.left) == "text":
            for arg in ast.walk(node.comparators[0]):
                if (
                    isinstance(arg, ast.Constant)
                    and isinstance(arg.value, str)
                    and re.fullmatch(r"/[a-z][\w-]*(?: --[\w-]+)?", arg.value)
                ):
                    buckets["直接分派"].add(arg.value[1:])
    return buckets


def inventory():
    from misaka import extensions
    from misaka.cli import app, trace
    from misaka.cli.setup_wizard import SECTIONS
    from misaka.core.skills.catalog import OPERATIONS as SKILL_OPERATIONS
    from misaka.core.skills.catalog import validate as validate_skill_operations
    from misaka.core.slash_commands import (
        _LOCAL_ALIAS_SLASH_COMMANDS,
        BUILTIN_SLASH_COMMANDS,
    )
    from misaka.extensions.misaka_lcm.host import operators
    from misaka.extensions.reading import cli as reading
    from misaka.serve.action_catalog import catalog
    from misaka.serve.lcm import catalog as lcm_catalog
    from misaka.serve.service_catalog import catalog as service_catalog

    operations = defaultdict(set)
    flags = defaultdict(set)

    def visit(parser, name):
        for arg in parser._actions:
            if isinstance(arg, argparse._SubParsersAction):
                for sub, other in arg.choices.items():
                    operations[name].add(sub)
                    visit(other, (name + " " + sub).strip())
            elif not arg.option_strings and arg.choices:
                operations[name].update(map(str, arg.choices))
            elif arg.option_strings and "--help" not in arg.option_strings:
                opt = "/".join(arg.option_strings)
                flags[name].add(
                    opt + ("=" + ",".join(map(str, arg.choices)) if arg.choices else "")
                )

    bundled = extensions.commands()
    visit(app._parser(bundled), "")
    visit(reading.parser(), "read")
    # The theme extension builds its parser inside command(). Inspect it without
    # invoking a command that can write or remove user themes.
    theme = function(syntax("extensions/theme/__init__.py"), "command")
    for call in ast.walk(theme):
        if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr == "add_parser":
            operations["theme"].add(ast.literal_eval(call.args[0]))
        if isinstance(call, ast.Call) and ast.unparse(call.func) == "p_imp.add_argument":
            flags["theme import"].update(option_strings(call))
    trace_parser = argparse.ArgumentParser()
    trace.parser_options(trace_parser)
    visit(trace_parser, "trace")
    operations["setup"].update(SECTIONS)
    source = syntax("cli/app.py")
    operations["task"].update(alternatives(function(source, "_cmd_task"), "op"))
    if any(
        isinstance(v, ast.Attribute) and v.attr == "delete"
        for v in ast.walk(function(source, "_cmd_task"))
    ):
        operations["task"].add("ID --delete")
    research = function(source, "_cmd_research")
    operations["research"].update(alternatives(research, "args.goal"))
    operations["research"].update(alternatives(research, "getattr(args, 'goal', None)"))
    operations["auth"].update(alternatives(syntax("cli/auth_command.py"), "sub"))
    mcp = syntax("extensions/mcp/cli.py")
    operations["mcp"].update(alternatives(function(mcp, "runMcpCommand"), "command"))
    operators_ast = syntax("extensions/misaka_lcm/host/operators.py")
    operations["lcm"].update(operators.COMMANDS)
    operations["lcm"].update(alternatives(operators_ast, "args[:1]"))
    lcm = function(
        syntax("extensions/misaka_lcm/vendor/command.py"), "handle_lcm_command"
    )
    operations["lcm"].update(alternatives(lcm, "head"))
    flags["lcm"].update(option_strings(operators_ast))
    for key, name in {
        "auth": "cli/auth_command.py",
        "config": "cli/package_manager.py",
        "doctor": "extensions/windows_repair/__init__.py",
        "research --desk": "cli/project_link.py",
    }.items():
        flags[key].update(option_strings(syntax(name)))
    # MCP parameters are specified as typed dictionaries, and --as is consumed by the role wrapper.
    for node in ast.walk(mcp):
        if not isinstance(node, ast.Dict):
            continue
        for k, v in zip(node.keys, node.values, strict=True):
            if isinstance(k, ast.Constant) and isinstance(v, ast.Constant):
                if v.value in ("flag", "value", "list"):
                    flags["mcp"].add("--" + k.value)
                elif (
                    isinstance(v.value, str)
                    and v.value.startswith("--")
                    and k.value.startswith("-")
                ):
                    flags["mcp"].update([k.value, v.value])
    flags["mcp"].update(
        option_strings(function(syntax("extensions/mcp/__init__.py"), "_takeRole"))
    )
    engine = function(syntax("cli/args.py"), "parseArgs")
    flags["引擎参数"].update(option_strings(engine))
    flags["auth"].update(flags["引擎参数"] & {"--model", "--provider"})
    flags["引擎参数"].discard("--mode")
    flags["引擎参数"].add("--mode=" + ",".join(sorted(alternatives(engine, "mode"))))
    slash = registered_commands()
    slash["内置"] = {c.name for c in BUILTIN_SLASH_COMMANDS}
    slash["本地"] = {c.name for c in _LOCAL_ALIAS_SLASH_COMMANDS}
    slash["直接分派"] -= slash["内置"] | slash["本地"]
    entries = catalog(
        {"nativeReading", "projectLinks", "feedback", "teamActions", "researchGraph"},
        True,
        True,
    )
    actions = {
        row["id"]: (row["alias"], row["labels"]["zh-CN"], row["effect"])
        for row in entries
    }
    if len(entries) != len(actions) or len({r["alias"] for r in entries}) != len(
        entries
    ):
        raise ValueError("桌面动作编号或调用名称重复")
    contracts = {row["id"]: row for row in entries}
    validate_contracts(contracts)
    validate_skill_operations(operations["skills"])
    skill_operations = {row.id: row.public() for row in SKILL_OPERATIONS}
    if len(skill_operations) != len(SKILL_OPERATIONS):
        raise ValueError("Skills 操作目录编号重复")
    services = service_catalog()
    return {
        "operations": operations,
        "flags": flags,
        "slash": slash,
        "actions": actions,
        "contracts": contracts,
        "skillOperations": skill_operations,
        "lcmOperations": {row["id"] for row in lcm_catalog()},
        "webOperations": {row.id.removeprefix("web."): row.status for row in services.web},
        "mcpOperations": {row.id for row in services.mcp},
        "bundled": set(bundled),
    }


# Each row is an explicit product decision. Additions do not inherit their parent's
# status. In particular a shared verb is not proof that two commands do the same thing.
TOP = """
goal|局部|research|持续目标面板可创建、授权、暂停、恢复、停止与核验，命令行可使用配对连接。
setup|局部|settings|首次配置与项目设置。终端环境和网络设置分开处理。
update|代理|maintenance|检查桌面发行版本。不能更新用户的 CLI 源代码。
uninstall|代理|maintenance|由操作系统卸载程序，默认保留项目。桌面不提供 --full 清空资料。
chat|局部|chat|模型、材料、技能与会话可选。未接管正在运行的外部终端。
panel|代理|board|工作台组织项目与研究，无法操控终端窗格。
net-daemon card-shell ally-card ally-bridge|受限|-|内部进程入口，工作台不直接启动。
allies|待补|-|未列出 CLI 的外部盟友及接单能力。
net|受限|-|外部终端状态与命令注入不纳入工作台。
init|代理|links|工作台新建或连接项目，不自动初始化外部 Git。
create|直达|team|在成员与协作中创建成员。
remove|受限|team|不直接物理清除常驻成员资料。
dm|局部|sister|项目内指名联系成员，正文与历史需确认，不继承 CLI 外部队列。
task|局部|task|项目卡片、依赖、投递和复核，保留范围限制。
board|局部|board task|研究任务板与项目待办，未接管外部 CLI 卡片。
research|局部|research research.deep research.graph research.history|常规研究、深度、并行与历史分开，执行权按当前研究核对。
usage|局部|session.usage settings|查看所选会话的用量与请求回执，未覆盖完整跨会话 CLI 报表。
trace|局部|settings|在“上下文与用量”查看所选会话的请求与检索记录。
web|局部|connections|只开放授权的连接与指定检索服务。
moa|局部|model.presets|管理桌面账户中的原生模型组合，选择并映射到项目角色，生效前核对。
skills|局部|market skill|按项目安装、校验、启用与回退。分发和组织级功能见明细。
bundles|局部|bundles|项目方法组合与 CLI 的角色文件分开保存。
doc|局部|doc.add doc.list doc.verify extract|本地材料、检索和引文核对，保留选择的页段。
auth|局部|models|连接状态与官方登录，拒绝输出凭据。
config|代理|settings|应用与项目偏好，未开放任意项目脚本。
serve|代理|-|桌面管理自己的本机服务，独立浏览器需配对。
mcp|局部|connections|限已绑定连接与批准的工具。
lcm|局部|settings session.usage session.compact|从设置进入“上下文与用量”。维护写入先预览再确认，手动压缩另有入口。
read|局部|read|以所选材料和阅读分支为范围。
doctor|代理|maintenance|本机诊断，不直接代替 CLI 权限修复。
theme|直达|appearance|启用主题扩展后，在外观设置的主题工作室管理桌面主题。
"""
OPERATIONS = """
theme|list|直达|appearance|查看内置、社区预设与本机自定义主题。
theme|import|直达|appearance|导入 Misaka JSON、DSH JSON 或 Ghostty 文件，可在保存前预览并修改标识和名称。
theme|export|直达|appearance|以 Misaka JSON 格式导出主题。
theme|delete|直达|appearance|只允许删除自定义主题。
setup|model sisters skills documents research project|局部|settings|可从各设置页进入。角色和材料管理范围见下文。
setup|environment|代理|maintenance|安装版内置运行环境，提供诊断。
setup|web|局部|connections|在资料连接中查看 Web 服务和账户，配置变更先预览再确认。
task|add start|局部|task|可指定成员和前置依赖，发送前预览。未覆盖 CLI 所有参数。
task|ID --delete|受限|-|保留历史记录。
net|status panes explain|待补|-|未展示外部守护进程和窗格。
net|read send close stop run-card|受限|-|不控制外部终端进程。
trace|last show analyze|局部|settings|在“上下文与用量”选择当前项目的会话，打开“用量与 trace”。
research|verify|局部|doc.verify links|可核对原句或获准项目记录，不等于全部离线报告审查。
web|configure status set unset providers setup enable disable accounts login logout|局部|connections|本机读取不调用模型，配置写入逐次预览确认。设备登录限已接入的 xAI 通道。
web|browser-status browser-providers browser-setup browser-install browser-connect browser-disconnect gateway-login gateway-logout gateway-status|受限|-|不接管外部浏览器与网关会话。
moa|list configure|局部|model.presets|显示、编辑和设定默认组合，不会隐式执行模型请求。
moa|delete|受限|-|桌面不直接物理清除组合。
bundles|list show save delete|局部|bundles|工作台管理项目组合，角色目录及覆盖规则单独处理。
doc|add list|直达|doc.add doc.list|选择文件并浏览材料库。
doc|scan|局部|connections|显式选择和刷新文件夹，不默认扫描当前目录。
doc|find verify|直达|extract doc.verify|返回本机原文位置，核对引文仍需作者判断。
doc|tree|局部|read|原文目录按文本层可用标题或首行。
auth|check|局部|models|验证连接，凭据不出现在结果中。
auth|print-api-key print-bearer-token|受限|-|桌面不导出密钥和访问令牌。
mcp|help|代理|connections|在连接界面查看支持的能力。
mcp|add list remove|局部|connections|按项目添加、选择和撤销账户。工具和角色授权单独管理，不运行任意外部命令。
mcp|login logout|局部|connections|按适配的服务登录与断开，未覆盖通用 OAuth 参数。
read|open|局部|read|从本地材料进入，远程 URL 需先通过批准的连接导入。
read|act|直达|read|见以下八项。
read|fork compare reread graph|局部|read|已授权材料与阅读记录范围内的分支、对比和重读。
read|chat|待补|read|普通对话不能替代 CLI 中持续运行的领读会话。
read act|overview reconstruct presuppose transform compare translate reread generate|直达|read|按所选读法进入共读，真实模型结果须另验。
lcm|help status|局部|settings session.usage|查看操作说明、诊断和会话用量。
lcm|doctor|局部|settings|检查数据库、索引与保留状态。修复前预览并备份，清理还需启用 LCM_DOCTOR_CLEAN_APPLY_ENABLED。
lcm|rollups assertions|局部|settings|查看汇总状态，按会话重建时间汇总或分批重建断言。重建断言可能调用模型。
lcm|preset|局部|settings|查看预设和建议，应用预设仅显示变更预览。
lcm|embed|局部|settings|预热或分批回填向量，执行时可能调用模型。向云端发送原文需额外确认。
lcm|backup|直达|settings|确认后为现有 LCM 数据库创建带时间戳的 SQLite 备份。恢复需停用 LCM 后手动操作。
lcm|repair|局部|settings|预览本项目会话中需要标注的旧检查点摘要，确认后逐文件备份并修复。
lcm|rotate|局部|settings|为所选会话创建滚动备份后推进生命周期边界，保留原始消息。
lcm|clear import externalize-backfill state-embedding-backfill|受限|-|未开放清空缓存、导入和这两类维护脚本。
skills|list pending approve reject ledger rollback usage audit setup|局部|market|查看、审核、版本与使用记录仅限工作台项目。
skills|hub-browse hub-inspect hub-install hub-installed hub-search hub-uninstall hub-update hub-update-check|局部|market|精选方法和可审查的 GitHub 方法，未涵盖所有 CLI 仓库。
skills|scan mode adopt pin unpin archive restore optional-list optional-restore|局部|market|服务层已接入；变更先预览确认，归档与恢复保留原字节和回执。
skills|sync-on sync-off sync-device sync-pull sync-push sync-status org-clear org-propose org-pull|局部|market|设备与组织范围在预览中明示；远端操作需确认精确来源，未知结果不重放。
skills|curator-status curator-run curator-pause curator-resume generation-activate generation-status|局部|market|整理与批次激活复用 core 状态、备份和 writer generation；模型辅助整理默认关闭。
skills|backup backups restore-backup hub-snapshot-export hub-snapshot-import|局部|market|备份、快照与恢复复用现有角色存储和事务，不另建技能数据库。
skills|tap-add tap-list tap-remove bundled-diff bundled-modified bundled-opt-in bundled-opt-out bundled-remove bundled-reset bundled-sync|局部|market|第三方来源与随包文件变更先预览；服务不接受任意目录或脚本执行。
skills|hub-publish|受限|-|不发布第三方代码或替作者公开投稿。
"""
SLASH = """
theme-packs|直达|appearance|在主题工作室查看桌面预设和已保存的自定义主题。
goal|局部|research|持续目标面板与终端连接同一本机服务，按项目和版本控制目标。
settings|直达|settings|设置中心。
model|直达|models|选择模型和服务。
tree|局部|session.tree|读取当前会话树，切换与另开分支需区分。
thinking|直达|thinking|按已声明能力选择窗口与推理档位。
scoped-models|待补|-|尚无终端快捷轮换分组。
export|局部|session.export|按可见内容导出，保留隐私限制。
import|局部|maintenance|历史副本只读，不恢复原执行权。
share|受限|-|未开放公开分享会话。反馈走单独预览。
copy|直达|session.copy|复制末次可见回答。
name|直达|session.organize|修改会话显示名。
session|局部|session.usage|显示当前会话用量。
hotkeys|局部|settings|桌面键位适用范围与终端不同。
fork clone|直达|session.fork session.clone|先预览分支或副本。
trust|代理|links|逐项目和材料授权，不扩大为终端目录信任。
login logout|局部|models|仅支持已接入服务的登录与移除。
new resume|直达|session.new session.resume|新开会话或从历史中查找。
compact|直达|session.compact|作者检查摘要后写入原生会话压缩记录。
reload|待补|-|刷新窗口不能等同重载所有终端资源。
quit|代理|-|系统退出前检查运行中的任务。
clear|受限|-|保留原始记录。
board|局部|board|打开项目和待办。
debug|受限|maintenance|仅可导出脱敏诊断。
new --carry|局部|session.carry|携带本机可见摘要新开会话，不复制整个上下文引擎。
sister|局部|sister team|可选成员并发送问题，不切换 CLI 身份。
create|直达|team|新增协作者。
remove|受限|team|不直接物理清除常驻成员资料。
research|局部|research research.deep research.graph|先核对计划、材料与预算。
skill|局部|skill|只选已启用方法，不执行旧技能目录里的脚本。
reload-skills|待补|-|工作台扫描技能不会重载终端会话命令。
skill-mode|局部|market|在技能操作目录中查看写入策略，预览并确认后可切换 off、forbid、ask、allow。
learn refine|局部|market|可提炼私人方法，未接入终端自动学习机制。
agents commit|受限|-|不执行通用子进程与版本提交。
read|局部|read|取决于本机服务的阅读能力。
llama|待补|models|可配置本机模型，但未接管下载和路由。
mcp|局部|connections|只开放已支持的连接与动作。
lcm lcm-settings|局部|settings session.usage|在“上下文与用量”查看会话记录、维护 LCM 或配置自动召回。召回偏好影响全局，启用时会探测嵌入服务。
"""
DYNAMIC = """
技能 方法组合|局部|skill bundles|按本项目已安装且获准的方法解析。名称随用户安装变化。
提示模板|待补|-|不扫描用户私有提示文件。内置读法不能等同动态模板。
会话扩展|受限|connections|使用已绑定工具，不装入任意会话代码。
"""
# GUI-only commands and dedicated actions without a one-to-one CLI verb.
EXTRAS = {"help", "appearance", "feedback", "search.all"}


def check_names(label, observed, reviewed):
    new = sorted(set(observed) - set(reviewed))
    missing = sorted(set(reviewed) - set(observed))
    if new or missing:
        raise ValueError(f"{label} 未登记 {new}，已撤下 {missing}")


def rows(spec, grouped=False):
    for line in spec.strip().splitlines():
        fields = line.split("|")
        prefix = fields.pop(0) if grouped else ""
        names, status, links, note = fields
        if status not in {"直达", "局部", "受限", "待补", "代理"}:
            raise ValueError(status)
        keys = [names] if "--" in names else names.split()
        linked = [] if links == "-" else links.split()
        if prefix == "read act":
            linked = ["read." + name for name in keys]
        yield prefix, keys, status, linked, note


def validate_contracts(contracts):
    """Fail closed when a shipped action is missing any GUI-facing decision."""
    top = {
        "contractVersion", "id", "alias", "labels", "effect", "unavailable",
        "parameters", "modelPolicy", "permission", "cost", "recipient",
        "guiPath", "execution", "recovery",
    }
    parameter_fields = {
        "name", "type", "required", "default", "options", "descriptionKey",
    }
    parameter_types = {
        "string", "integer", "boolean", "identifier", "string[]",
        "identifier[]", "settings",
    }
    for key, row in contracts.items():
        missing = top - set(row)
        if missing:
            raise ValueError(f"动作 {key} 缺少契约字段 {sorted(missing)}")
        if row["contractVersion"] != 1 or row["id"] != key:
            raise ValueError(f"动作 {key} 的契约版本或编号无效")
        if not isinstance(row["alias"], str) or not row["alias"]:
            raise ValueError(f"动作 {key} 的调用名无效")
        if row["unavailable"] is not None and not isinstance(row["unavailable"], str):
            raise ValueError(f"动作 {key} 的不可用原因无效")
        if set(row["labels"]) != {"zh-CN", "ja", "en"} or not all(row["labels"].values()):
            raise ValueError(f"动作 {key} 缺少三语标签")
        if row["effect"] not in {"open", "read", "session"}:
            raise ValueError(f"动作 {key} 的效果无效")
        names = set()
        for parameter in row["parameters"]:
            absent = parameter_fields - set(parameter)
            if absent:
                raise ValueError(f"动作 {key} 的参数缺少 {sorted(absent)}")
            name = parameter["name"]
            if not re.fullmatch(r"[a-z][A-Za-z0-9]*", name) or name in names:
                raise ValueError(f"动作 {key} 的参数名无效或重复：{name}")
            names.add(name)
            if parameter["type"] not in parameter_types:
                raise ValueError(f"动作 {key} 的参数类型无效：{name}")
            if type(parameter["required"]) is not bool:
                raise ValueError(f"动作 {key} 的必填标记无效：{name}")
            if parameter["options"] is not None and not isinstance(parameter["options"], list):
                raise ValueError(f"动作 {key} 的可选值无效：{name}")
            if not parameter["descriptionKey"]:
                raise ValueError(f"动作 {key} 缺少参数说明键：{name}")
            unknown_bounds = set(parameter) - parameter_fields - {
                "minItems", "maxItems", "minimum", "maximum", "minLength", "maxLength",
            }
            if unknown_bounds:
                raise ValueError(f"动作 {key} 的参数约束未登记：{sorted(unknown_bounds)}")
            for bound in ("minItems", "maxItems", "minimum", "maximum", "minLength", "maxLength"):
                if bound in parameter and type(parameter[bound]) is not int:
                    raise ValueError(f"动作 {key} 的参数约束类型无效：{name}.{bound}")
            default = parameter["default"]
            kind = parameter["type"]
            valid = (
                default is None
                or (kind in {"string", "identifier"} and isinstance(default, str))
                or (kind == "integer" and type(default) is int)
                or (kind == "boolean" and type(default) is bool)
                or (kind in {"string[]", "identifier[]"} and isinstance(default, list)
                    and all(isinstance(item, str) for item in default))
                or (kind == "settings" and isinstance(default, dict))
            )
            if not valid:
                raise ValueError(f"动作 {key} 的参数默认值类型无效：{name}")
            if default is not None and parameter["options"] and default not in parameter["options"]:
                raise ValueError(f"动作 {key} 的参数默认值不在可选范围内：{name}")
        policy = row["modelPolicy"]
        if set(policy) != {
            "requiresModel", "allowedModels", "allowModelOverride",
            "allowReasoningOverride", "allowContextWindowOverride",
            "allowMaxOutputOverride", "source",
        }:
            raise ValueError(f"动作 {key} 的模型策略不完整")
        if type(policy["requiresModel"]) is not bool or any(
            type(policy[name]) is not bool for name in (
                "allowModelOverride", "allowReasoningOverride",
                "allowContextWindowOverride", "allowMaxOutputOverride",
            )
        ):
            raise ValueError(f"动作 {key} 的模型策略标记无效")
        if policy["allowedModels"] not in {
            "none", "configured", "selected", "confirmed-roles", "member-role"
        } or policy["source"] not in {"none", "project-preferences", "confirmed-plan"}:
            raise ValueError(f"动作 {key} 的模型来源无效")
        permission = row["permission"]
        if set(permission) != {"capabilities", "workspace", "materials", "members", "external"}:
            raise ValueError(f"动作 {key} 的权限契约不完整")
        if not permission["capabilities"] or permission["workspace"] != "required":
            raise ValueError(f"动作 {key} 的项目权限无效")
        if not all(isinstance(item, str) and item for item in permission["capabilities"]):
            raise ValueError(f"动作 {key} 的能力列表无效")
        if type(permission["external"]) is not bool:
            raise ValueError(f"动作 {key} 的外部权限标记无效")
        if permission["materials"] not in {"none", "selected", "approved-run"}:
            raise ValueError(f"动作 {key} 的材料范围无效")
        if permission["members"] not in {"none", "selected", "project-roster"}:
            raise ValueError(f"动作 {key} 的成员范围无效")
        cost = row["cost"]
        if set(cost) != {"kind", "modelCalls", "budgetSource", "mayIncurProviderFee"}:
            raise ValueError(f"动作 {key} 的费用契约不完整")
        if cost["kind"] not in {"zero", "possible"} or not cost["budgetSource"]:
            raise ValueError(f"动作 {key} 的费用来源无效")
        if cost["kind"] == "zero" and cost["modelCalls"] != 0:
            raise ValueError(f"动作 {key} 的零调用标记无效")
        if cost["kind"] == "possible" and cost["modelCalls"] is not None:
            raise ValueError(f"动作 {key} 的预估调用无效")
        if type(cost["mayIncurProviderFee"]) is not bool or cost["mayIncurProviderFee"] != (cost["kind"] != "zero"):
            raise ValueError(f"动作 {key} 的费用提示无效")
        recipient = row["recipient"]
        if set(recipient) != {"kind", "selection"} or recipient["kind"] not in {
            "local", "member", "external"
        }:
            raise ValueError(f"动作 {key} 的接收者无效")
        if not isinstance(recipient["selection"], str) or not recipient["selection"]:
            raise ValueError(f"动作 {key} 的接收者选择无效")
        if not isinstance(row["guiPath"], str) or not row["guiPath"].startswith("/"):
            raise ValueError(f"动作 {key} 缺少工作台路径")
        execution = row["execution"]
        if set(execution) != {
            "mode", "preview", "execute", "handler", "sideEffects", "writes",
            "eventKind", "delegateRoute",
        }:
            raise ValueError(f"动作 {key} 的执行契约不完整")
        if execution["mode"] not in {"native", "client"} or execution["handler"] not in {
            "session", "verify", "client"
        }:
            raise ValueError(f"动作 {key} 的执行方式无效")
        if execution["preview"] != "/api/v1/actions/preview" or execution["execute"] != "/api/v1/actions/execute":
            raise ValueError(f"动作 {key} 的执行端点无效")
        if execution["sideEffects"] not in {"none", "local-read", "session-write"}:
            raise ValueError(f"动作 {key} 的副作用声明无效")
        if (
            type(execution["writes"]) is not bool
            or (execution["eventKind"] is not None and not isinstance(execution["eventKind"], str))
        ):
            raise ValueError(f"动作 {key} 的执行标记无效")
        if execution["delegateRoute"] is not None and not isinstance(execution["delegateRoute"], str):
            raise ValueError(f"动作 {key} 的委托端点无效")
        recovery = row["recovery"]
        if set(recovery) != {
            "duplicateRequest", "sameIdDifferentContent", "unknownReceipt",
            "staleRevision", "confirmation", "receiptRoute",
        }:
            raise ValueError(f"动作 {key} 的恢复契约不完整")
        if recovery["sameIdDifferentContent"] != "conflict" or recovery["unknownReceipt"] != "inspect-before-manual-retry":
            raise ValueError(f"动作 {key} 的恢复规则无效")
        if recovery["duplicateRequest"] != "return-original-receipt" or recovery["staleRevision"] != "refresh-and-preview" or recovery["confirmation"] != "digest-bound":
            raise ValueError(f"动作 {key} 的恢复规则无效")
        if recovery["receiptRoute"] != "/api/v1/receipts/{requestId}":
            raise ValueError(f"动作 {key} 的回执端点无效")


def document(data):
    validate_contracts(data["contracts"])
    ops, actions, slash = data["operations"], data["actions"], data["slash"]
    skill_ops = data["skillOperations"]
    check_names("Skills 操作", ops["skills"], skill_ops)
    web_ops = data["webOperations"]
    check_names("Web 操作", ops["web"], web_ops)
    lcm_ops = data["lcmOperations"]
    # Help and status are views. Automatic recall is exposed by /lcm-settings.
    lcm_groups = {"recall"}
    for group, names, status, _, _ in rows(OPERATIONS, grouped=True):
        if group == "lcm" and status in {"直达", "局部"}:
            lcm_groups.update(set(names) - {"help", "status"})
        if group in {"web", "skills"}:
            for name in names:
                support = web_ops[name] if group == "web" else skill_ops[name]["support"]
                if (status == "受限") != (support == "restricted"):
                    raise ValueError(f"{group} {name} 的限制状态与服务目录不符")
    check_names("LCM 操作分组", {key.split(".")[1] for key in lcm_ops}, lcm_groups)
    fixed = {
        name for group, values in slash.items() if group != "动态" for name in values
    }
    verbs = {(k, v) for k in ops if k for v in ops[k]}
    chunks = [
        ("顶层命令", TOP, {("", name) for name in ops[""]}),
        ("子命令和操作", OPERATIONS, verbs),
        ("交互式斜杠命令", SLASH, {("", name) for name in fixed}),
        ("动态名称来源", DYNAMIC, {("", name) for name in slash["动态"]}),
    ]
    linked = set(EXTRAS)
    for title, spec, observed in chunks:
        reviewed = set()
        for group, names, _, links, _ in rows(spec, spec == OPERATIONS):
            linked.update(links)
            for name in names:
                if (group, name) in reviewed:
                    raise ValueError(f"重复登记 {group} {name}")
                reviewed.add((group, name))
        check_names(title, observed, reviewed)
    check_names("桌面动作", actions, linked)

    out = [
        "# Misaka Desktop 与 CLI 操作对照",
        "",
        (
            f"按本仓的注册表核对了 {len(ops[''])} 个顶层命令，其中有 {len(data['bundled'])} 个随包扩展命令。"
            f"下表另列 {len(verbs)} 个命令操作与读法。交互终端有 {len({name.split()[0] for name in fixed})} 个固定斜杠名称，"
            f"另有参数变体和动态入口。桌面动作目录有 {len(actions)} 项，Skills 操作目录有 {len(skill_ops)} 项。各入口含义有重叠，不能相加计算覆盖率。"
        ),
        "",
        (
            "在输入框中输入 `/` 查看可用动作，具体选项取决于本机服务版本、项目、文献和会话。"
            "“直达”表示有对应的用户操作。“局部”只支持列明的用途。“代理”表示由桌面或操作系统承担相近的功能。"
            "“待补”表示缺少对应功能。“受限”表示有意限制权限。本表按代码登记，实际通过的场景另看验收结果。"
        ),
        "",
        "CLI 读取 cli/app.py 的实际解析器和 extensions.commands()。随包命令为 "
        + "、".join(sorted(data["bundled"]))
        + "。"
        + f"按实际参数统计，skills 去重后有 {len(ops['skills'])} 项操作，web 有 {len(ops['web'])} 项。"
        f"LCM 按 {len(ops['lcm'])} 个首层操作登记。设置中的“上下文与用量”读取 "
        f"`/api/v1/lcm/operations` 的 {len(lcm_ops)} 个细分操作，包含只读和仅预览项。",
        "",
        (
            f"`/api/v1/service-catalog` 分别登记 Web 的 {len(web_ops)} 项操作"
            f"（{sum(value == 'restricted' for value in web_ops.values())} 项受限）"
            f"和 MCP 的 {len(data['mcpOperations'])} 项账户、工具与角色操作。"
            "Web 配置写入与 MCP 工具写入先预览再确认执行。结果未知时先回查，不自动重发。"
        ),
    ]
    for title, spec, _ in chunks:
        out.extend(
            [
                "",
                "## " + title,
                "",
                "| 入口 | 状态 | 工作台入口或相邻功能 | 说明 |",
                "|---|---|---|---|",
            ]
        )
        for group, names, status, links, note in rows(spec, spec == OPERATIONS):
            prefix = "/" if spec == SLASH else ""
            listing = "、".join("`" + prefix + name + "`" for name in names)
            if group:
                listing = "`" + group + "`　" + listing
            gui = "、".join("`/" + actions[key][0] + "`" for key in links)
            out.append(f"| {listing} | {status} | {gui or '—'} | {note} |")
        if spec == SLASH:
            out.extend(["", "固定名称按来源追踪，含调试命令及带参数变体。", ""])
            for group in ("内置", "本地", "直接分派", "核心", "随包扩展"):
                out.append(
                    f"- {group}　"
                    + "、".join("`/" + k + "`" for k in sorted(slash[group]))
                )
    out.extend(["", "## 服务操作编号", "",
                "以下编号取自服务目录。编号变化时需要复核上表中的入口、权限与支持状态。", ""])
    for label, entries in (("LCM", lcm_ops), ("MCP", data["mcpOperations"])):
        out.append(f"- {label}　" + "、".join(f"`{entry}`" for entry in sorted(entries)))
    out.extend(
        [
            "",
            "## 参数与差异",
            "",
            (
                "下列选项由相应解析器识别。内部引擎的开关不能直接作为顶层命令使用，工作台也不解析任意命令行。"
                "未列自由文本、用户提供的第三方参数及 LCM 内部维护脚本参数。"
            ),
            "",
            "- 模型、推理强度、输入材料、会话续接和研究预算由工作台明确选择。一次性覆盖不能改变已批准工作。",
            "- 并行研究使用独立预览。已有计划的节点限额变更、分支重开和审批选项不能从新建入口推断。",
            "- CLI 项目只按本次交接授权运行。不能通过原始参数透传进程、文件、密钥、外部工具或其他项目权限。",
            "",
            "| 解析位置 | 选项 |",
            "|---|---|",
        ]
    )
    for path, options in sorted(data["flags"].items()):
        flags = "、".join("`" + x + "`" for x in sorted(options))
        out.append(f"| {path or '全局'} | {flags} |")
    out.extend(
        [
            "",
            "## 桌面动作目录",
            "",
            (
                "记录动作编号、输入框入口、工作台路径及目录声明的第一步。"
                "完整 typed 参数、模型、权限、费用、接收者、执行与恢复字段由 `/api/v1/actions` 返回；"
                "打开功能后仍需按各自规则确认发送和写入。契约示例见 [动作契约](action-contracts.md)。"
            ),
            "",
            "| 动作 ID | 调用 | 名称 | 参数 | 模型 | 费用 | 接收者 | 工作台路径 | 第一步 |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
    )
    for key, (alias, label, effect) in sorted(actions.items()):
        step = {"open": "打开或选择", "read": "本机读取", "session": "会话操作"}[effect]
        row = data["contracts"][key]
        parameters = "、".join(f"`{p['name']}`" for p in row["parameters"]) or "—"
        model = "需要" if row["modelPolicy"]["requiresModel"] else "不需要"
        cost = "零调用" if row["cost"]["kind"] == "zero" else "可能调用"
        out.append(
            f"| `{key}` | `/{alias}` | {label} | {parameters} | {model} | {cost} | "
            f"{row['recipient']['kind']} | `{row['guiPath']}` | {step} |"
        )
    out.extend(
        [
            "",
            "## Skills 操作目录",
            "",
            (
                f"目录与 CLI 的 {len(skill_ops)} 个 Skills 操作逐一核对。参数列中的“必填”属于服务 API，CLI 自有参数仍以帮助为准。"
                "所有变更都先预览再确认执行，回执按请求编号幂等；未知结果只登记，不自动重放。"
            ),
            "",
            "| 操作 | 参数 | 权限 | 费用 | 接收者 | GUI 路径 | 执行模式 | 恢复规则 | 支持状态 |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
    )
    support_labels = {"supported": "已支持", "partial": "局部支持", "restricted": "受限"}
    mode_labels = {"read": "只读", "preview-execute": "预览→确认→执行", "read-or-preview-execute": "只读或预览→确认→执行"}
    for key, row in sorted(skill_ops.items()):
        params = []
        for item in row["parameters"]:
            label = item["name"] + ("（必填）" if item["required"] else "")
            if item.get("choices"):
                label += "=" + "|".join(item["choices"])
            params.append(label)
        cost = row["cost"]
        fees = []
        if cost["network"] != "none":
            fees.append("网络" + ("写入" if cost["network"] == "write" else "读取"))
        if cost["model"] != "none":
            fees.append("模型" + ("可选" if cost["model"] == "optional" else "必需"))
        if cost["billing"] != "none":
            fees.append("计费=" + cost["billing"])
        status = support_labels[row["support"]]
        if row["reason"]:
            status += "：" + row["reason"]
        out.append(
            f"| `{key}` | {'、'.join('`' + p + '`' for p in params) or '—'} "
            f"| {'、'.join(row['permissions'])} | {'、'.join(fees) or '无'} "
            f"| {row['recipient']} | `{row['guiPath']}` | {mode_labels[row['executionMode']]} "
            f"| {row['recovery']} | {status} |"
        )
    out.extend(
        [
            "",
            "## 复核",
            "",
            (
                "在 Agent 仓库中运行 `python scripts/check_desktop_actions.py --check`。检查读取 CLI、随包注册代码和桌面服务动作目录，"
                "不运行用户命令。新增入口需要先在脚本中明确归类。审查差异后用 `--write` 重建本表，再核对 GUI 处理函数和实际界面测试。"
            ),
        ]
    )
    return "\n".join(out) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--write", action="store_true")
    args = parser.parse_args(argv)
    sys.path.insert(0, str(ROOT))
    text = document(inventory())
    if args.write:
        DOC.write_text(text, encoding="utf-8", newline="\n")
    else:
        actual = DOC.read_text(encoding="utf-8")
        if actual != text:
            print(
                "".join(
                    difflib.unified_diff(
                        actual.splitlines(True),
                        text.splitlines(True),
                        DOC.name,
                        "registered",
                    )
                )
            )
            return 1
    print("Checked desktop action coverage")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
