"""Immutable, project-local text skill versions, separate from built-in releases."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException

from misaka.core.skills import guard
from misaka.core.skills.vendor.skills_hub_install import bundle_content_hash
from misaka.core.skills.vendor.skills_hub_models import SkillBundle, _parse_frontmatter

from . import market_github as gh
from . import workspaces

TOOLS = (
    "documents.read",
    "literature.search",
    "citation.lookup",
    "zotero.read",
    "zotero.create",
    "zotero.note",
    "files.export",
    "table.calculate",
)
MCP = re.compile(r"mcp\.[\w.-]{1,100}", re.ASCII)
TEXT_ONLY = re.compile(
    r"(?:^|\s)(?:python3?|node|npx|pip|bash|powershell|cmd\.exe)\s+[\w./-]|(?:^|[\s/])scripts/[\w.-]+",
    re.IGNORECASE | re.MULTILINE,
)


class Request(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    location: str = Field(default="", max_length=750)
    id: str = Field(default="", max_length=84)
    version: str = Field(default="", max_length=64)
    source: Literal["github", "personal"] = "github"
    title: str = Field(default="", max_length=90)
    instruction: str = Field(default="", max_length=12_000)
    tools: list[str] = Field(default_factory=list, max_length=12)


def _hash(data):
    raw = json.dumps(
        data, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode()
    return hashlib.sha256(raw).hexdigest()


def _digest(entry):
    return _hash(
        {
            k: entry.get(k)
            for k in (
                "source",
                "id",
                "version",
                "license",
                "licenseFiles",
                "author",
                "title",
                "texts",
                "requires",
                "blocked",
            )
        }
    )


def declared(fm):
    metadata = fm.get("metadata")
    details = metadata.get("misaka") if isinstance(metadata, dict) else None
    groups = [fm.get("allowed-tools", [])]
    if isinstance(details, dict):
        groups.append(details.get("tools", []))
    tools = []
    for group in groups:
        if isinstance(group, str):
            group = re.split(r"[\s,]+", group.strip())
        if (
            not isinstance(group, list)
            or not all(isinstance(x, str) and len(x) <= 108 for x in group)
            or len(group) > 24
        ):
            raise HTTPException(409, "工具声明格式无效，请查看原仓库。")
        tools.extend(group)
    return list(dict.fromkeys(filter(bool, tools)))


def _review(entry):
    files = entry["texts"]
    blocked = entry["blocked"]
    text = files["SKILL.md"]
    if entry["source"] == "github":
        try:
            fm = _parse_frontmatter(text)
        except (RecursionError, ValueError):
            fm = {}
        declared_license = fm.get("license")
        if (
            isinstance(declared_license, str)
            and declared_license.strip()
            and not entry.get("licenseFiles")
        ):
            entry["license"] = declared_license.strip()[:150]
        name = fm.get("name")
        desc = fm.get("description")
        if (
            not isinstance(name, str)
            or not name.strip()
            or len(name) > 100
            or not isinstance(desc, str)
            or not desc.strip()
        ):
            blocked.append("缺少有效的技能名称或用途说明。")
        else:
            entry["title"] = name.strip()
            entry["result"] = desc.strip()[:650]
        entry["requires"] = declared(fm)
        if entry["license"] in ("未知", "NOASSERTION"):
            blocked.append("无法识别仓库许可证，请先核对原仓库许可。")
    if any(TEXT_ONLY.search(gh.prose(t)) for t in files.values()):
        blocked.append("需要运行仓库程序，当前没有经过审核的等价实现。")
    unavailable = [
        t for t in entry["requires"] if t not in TOOLS and not MCP.fullmatch(t)
    ]
    if unavailable:
        blocked.append("无法绑定以下工具 · " + "、".join(unavailable))
    findings = [f for file, txt in files.items() for f in guard.scan_text(txt, file)]
    entry["review"] = guard._determine_verdict(findings)
    if entry["review"] != "safe":
        blocked.append("未通过 Skills Hub 内容检查，请选择其他版本。")
    entry["findings"] = [f"{f.file} · {f.line} · {f.pattern_id}" for f in findings[:15]]
    entry["files"] = list(files)
    entry["hubDigest"] = bundle_content_hash(
        SkillBundle(
            name=entry["id"],
            files=files,
            identifier=entry["id"],
            source=entry["source"],
            trust_level="community",
        )
    )
    entry["digest"] = _digest(entry)
    entry["reviewedAt"] = datetime.now(UTC).isoformat()
    entry["blocked"] = blocked[:25]
    return entry


def _schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS desk_skill_reviews (
        workspace TEXT, id TEXT, version TEXT, digest TEXT, data TEXT, installed INTEGER DEFAULT 0,
        PRIMARY KEY(workspace,id,version))""")


def _personal(cmd):
    title, instruction = cmd.title.strip(), cmd.instruction.strip()
    if not title or not instruction:
        raise HTTPException(400, "请填写私人方法的名称和指导文字。")
    if re.search(
        r"(?i)\b(?:sk-[a-z0-9_-]{16,}|(?:api[_-]?key|password)\s*[:=]\s*\S+)",
        instruction + " " + title,
    ):
        raise HTTPException(400, "请移除疑似凭据，再保存方法。")
    tools = sorted(set(cmd.tools))
    return {
        "id": "my-" + _hash(title)[:32],
        "title": title,
        "category": "私人方法",
        "author": "本人",
        "license": "仅本项目",
        "result": instruction[:180],
        "requires": tools,
        "source": "personal",
        "version": _hash([instruction, tools]),
        "texts": {"SKILL.md": f"# {title}\n{instruction}"},
        "blocked": [],
    }


def preview(root, wid, cmd):
    if cmd.id:
        with workspaces.catalog(root) as db:
            return lookup(db, wid, cmd.id, cmd.version, review=True)
    if cmd.source == "personal":
        data = _personal(cmd)
    else:
        if not gh.online(wid):
            raise HTTPException(403, "仅本机模式，无法获取新的 GitHub 文件。")
        data = gh.preview(wid, cmd.location.strip())
        if "choices" in data:
            return data
    entry = _review(data)
    if entry["blocked"]:
        return entry
    with workspaces.catalog(root) as db:
        _schema(db)
        params = (wid, entry["id"], entry["version"])
        db.execute(
            "INSERT OR IGNORE INTO desk_skill_reviews(workspace,id,version,digest,data) VALUES(?,?,?,?,?)",
            (*params, entry["digest"], json.dumps(entry, ensure_ascii=False)),
        )
        value = lookup(db, *params, review=True)
        if value["digest"] != entry["digest"]:
            raise HTTPException(409, "同一版本的内容发生变化，请重新核对。")
        return value


def lookup(db, wid, key, version, *, review=False):
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='desk_skill_reviews'"
    ).fetchone():
        row = db.execute(
            "SELECT data,digest,installed FROM desk_skill_reviews WHERE workspace=? AND id=? AND version=?",
            (wid, key, version),
        ).fetchone()
        if row and (review or row[2]):
            entry = json.loads(row[0])
            if (
                entry["id"] == key
                and entry["version"] == version
                and _digest(entry) == row[1] == entry["digest"]
                and not entry["blocked"]
            ):
                return entry
    raise HTTPException(409, "此版本未经本项目审核或已损坏，请重新预览。")


def external(key):
    return key.startswith(("gh-", "my-"))


@dataclass(frozen=True)
class External:
    title: str
    requires: list[str]


def guidance(files, question):
    """Keep the main method whole. Load small references or a relevant named template on demand."""
    remaining = 24000
    out = [gh.prose(files["SKILL.md"])]
    support = [(f, gh.prose(v)) for f, v in files.items() if f != "SKILL.md"]
    aliases = {
        "deductive": "演绎",
        "inductive": "归纳",
        "interview-questions": "访谈",
        "normalize": "标准化",
        "validation": "验证",
    }
    compact = sum(len(v) for _, v in support) <= remaining
    skipped = []
    for file, body in support:
        stem = PurePosixPath(file).stem.casefold()
        if (
            compact
            or stem in question.casefold()
            or (stem in aliases and aliases[stem] in question)
        ) and len(body) <= remaining:
            out.append(f"配套参考文件 {file}\n{body}")
            remaining -= len(body)
        else:
            skipped.append(file)
    if skipped:
        out.append(
            "未加载参考文件，不能据此声称查阅或执行过这些内容。" + "、".join(skipped)
        )
    return "\n\n".join(out)


def package(db, wid, key, version, *, review=False, question=""):
    item = lookup(db, wid, key, version, review=review)
    files = item["texts"]
    # A method is only expanded after role and revision checks. Never resolve arbitrary filesystem links.
    text = guidance(files, question)
    return External(item["title"], item["requires"]), text, item["digest"]


def catalog(db, wid, installed):
    result = []
    for key, record in installed.items():
        if not external(key):
            continue
        v = record["version"]
        item = lookup(db, wid, key, v)
        fields = (
            "title",
            "category",
            "author",
            "result",
            "requires",
            "source",
            "repo",
            "location",
            "license",
            "id",
        )
        result.append(
            {
                **{k: item[k] for k in fields if k in item},
                "latest": v,
                "hashes": {v: item["digest"]},
                "inputs": "",
                "example": "",
                "instruction": "",
                "revision": "",
            }
        )
    return result
