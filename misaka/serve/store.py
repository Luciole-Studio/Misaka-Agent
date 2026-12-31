"""Unified Desktop Store API bridging built-in methods, bundled optional skills,
and Hermes multi-source community skills into the shared CLI role store
(roles_root/last_order/skills/) with lightweight per-workspace overrides.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import secrets
import sqlite3
import tempfile
import time
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from misaka.config import home
from misaka.core.skills import distribution, guard, write
from misaka.core.skills.scope import SkillScope, is_excluded_skill_path, using_scope
from misaka.core.skills.vendor.skills_hub import HubLockFile, TapsManager
from misaka.core.skills.vendor.skills_hub_install import (
    _is_path_redirect,
    _resolve_lock_install_path,
    bundle_content_hash,
    quarantine_bundle,
)
from misaka.core.skills.vendor.skills_hub_models import (
    SkillBundle,
    _hermes_tags,
    _parse_frontmatter,
)
from misaka.core.skills.vendor.skills_hub_official import OptionalSkillSource
from misaka.core.skills.vendor.skills_hub_search import (
    create_source_router,
    parallel_search_sources,
)

from . import market, market_github, market_methods, market_reviews, workspaces
from . import skills as skills_api

BASE = "/api/v1/workspaces/{id}/store"
logger = logging.getLogger(__name__)
SCRIPT_NOTICE = "桌面端仅注入文字指导，脚本仅在 CLI 中运行"
SCRIPT_SUFFIXES = frozenset({
    ".py", ".sh", ".bash", ".zsh", ".ps1", ".bat", ".cmd",
    ".js", ".mjs", ".cjs", ".ts", ".rb", ".pl", ".php", ".exe", ".dll", ".so",
})

TrustTier = Literal[
    "builtin",
    "bundled_offline",
    "community_text_only",
    "community_privileged",
    "blocked",
]


class SearchBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    query: str = Field(default="", max_length=220)
    source: str = Field(default="all", max_length=64)
    category: str = Field(default="", max_length=120)
    online: bool = False
    limit: int = Field(default=40, ge=1, le=200)


class InspectBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(min_length=1, max_length=512)


class InstallBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(min_length=1, max_length=512)
    action: Literal["install", "remove", "update", "rollback"] = "install"
    version: str | None = Field(default=None, max_length=64)
    role: str = Field(default="", max_length=160)
    trustConfirmed: bool = False
    digest: str = Field(default="", max_length=128)


class ToggleBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(min_length=1, max_length=512)
    enabled: bool
    role: str | None = Field(default=None, max_length=160)


class TapAddBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    repo: str = Field(min_length=1, max_length=200)
    path: str = Field(default="skills/", max_length=180)


class TapDeleteBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    repo: str = Field(min_length=1, max_length=200)


def _schema(db: sqlite3.Connection) -> None:
    db.execute(
        """CREATE TABLE IF NOT EXISTS desk_skill_overrides (
            workspace TEXT NOT NULL,
            skill_id TEXT NOT NULL,
            enabled INTEGER NOT NULL,
            role TEXT NOT NULL DEFAULT '',
            grant TEXT NOT NULL DEFAULT '',
            updated_at REAL NOT NULL,
            PRIMARY KEY(workspace, skill_id)
        )"""
    )


    if "grant" not in _override_columns(db):
        db.execute("ALTER TABLE desk_skill_overrides ADD COLUMN grant TEXT NOT NULL DEFAULT ''")


def _override_columns(db: sqlite3.Connection) -> set[str]:
    return {row[1] for row in db.execute("PRAGMA table_info(desk_skill_overrides)")}


def _read_overrides(db: sqlite3.Connection, wid: str) -> dict[str, dict[str, Any]]:
    columns = _override_columns(db)
    if not columns:
        return {}
    # Read-only clients can access an old database before its first write.
    grant = "grant" if "grant" in columns else "''"
    rows = db.execute(
        f"SELECT skill_id, enabled, role, updated_at, {grant} FROM desk_skill_overrides WHERE workspace=?",
        (wid,),
    ).fetchall()
    return {
        row[0]: {"enabled": bool(row[1]), "role": row[2] or "", "updatedAt": row[3], "grant": row[4]}
        for row in rows
    }


def _save_override(
    db: sqlite3.Connection, wid: str, skill_id: str, enabled: bool, role: str = ""
) -> None:
    _schema(db)
    db.execute(
        """INSERT OR REPLACE INTO desk_skill_overrides
        (workspace, skill_id, enabled, role, updated_at, grant)
        VALUES(?,?,?,?,?,?)""",
        (wid, skill_id, 1 if enabled else 0, role, time.time(), secrets.token_hex(16)),
    )


def _delete_override(db: sqlite3.Connection, wid: str, skill_id: str) -> None:
    _schema(db)
    db.execute(
        "DELETE FROM desk_skill_overrides WHERE workspace=? AND skill_id=?",
        (wid, skill_id),
    )


def _scope(root: Path, wid: str) -> SkillScope:
    workspace = workspaces.workspace_path(root, wid)
    profile = home.path("roles_root") / "last_order"
    return SkillScope(profile, workspace)


def _script_files(file_names: list[str] | tuple[str, ...]) -> list[str]:
    out = []
    for rel in sorted(file_names):
        if Path(rel).suffix.lower() in SCRIPT_SUFFIXES:
            out.append(rel)
    return out


def classify_trust_tier(
    kind: Literal["builtin", "bundled", "community"],
    files: list[str] | tuple[str, ...],
    requires_tools: list[str] | tuple[str, ...] = (),
    scan_verdict: str = "safe",
    has_upstream_stub: bool = False,
) -> TrustTier:
    if scan_verdict == "dangerous":
        return "blocked"
    if kind == "builtin":
        return "builtin"
    has_scripts = bool(_script_files(files))
    if has_scripts or requires_tools or scan_verdict == "caution":
        return "community_privileged"
    if kind == "bundled" and not has_upstream_stub:
        return "bundled_offline"
    return "community_text_only"


def _strip_frontmatter(text: str) -> str:
    stripped = text.lstrip("\ufeff")
    if stripped.startswith("---"):
        parts = re.split(r"^---\s*$", stripped, maxsplit=2, flags=re.MULTILINE)
        if len(parts) == 3:
            return parts[2].strip()
    return stripped.strip()


def _skill_directories(root: Path):
    """Prune redirects before descending, including junctions on Windows."""
    if _is_path_redirect(root):
        return
    for current, dirs, files in os.walk(root):
        path = Path(current)
        dirs[:] = [d for d in dirs if not d.startswith(".") and not _is_path_redirect(path / d)]
        if "SKILL.md" in files and path != root:
            yield path


def _bundle_files(root: Path, path: Path) -> dict[str, bytes]:
    """Never follow redirects or fall back to the lock digest for unreadable files."""
    files: dict[str, bytes] = {}
    try:
        relative = path.relative_to(root)
        if not relative.parts or ".." in relative.parts or _is_path_redirect(root):
            return {}
        current = root
        for part in relative.parts:
            current /= part
            if _is_path_redirect(current):
                return {}
        if not path.resolve().is_relative_to(root.resolve()):
            return {}
        pending = [path]
        while pending:
            for f in pending.pop().iterdir():
                if _is_path_redirect(f):
                    return {}
                if f.is_dir():
                    pending.append(f)
                elif f.is_file():
                    files[f.relative_to(path).as_posix()] = f.read_bytes()
                else:
                    return {}
    except (OSError, ValueError, RuntimeError):
        return {}
    return files if "SKILL.md" in files else {}


def _live_bundle_digest(files: dict[str, bytes], name: str) -> str:
    if not files:
        return ""
    return bundle_content_hash(
        SkillBundle(name=name, files=files, source="local", identifier=name, trust_level="community")
    )


def _installed_global_map(scope: SkillScope) -> dict[str, dict[str, Any]]:
    """Map installed global skills in roles_root/last_order/skills/ by identifier and name."""
    skills_root = scope.profile / "skills"
    by_name: dict[str, dict[str, Any]] = {}
    if _is_path_redirect(skills_root):
        return by_name
    with using_scope(scope):
        lock = HubLockFile()
        try:
            data = {} if _is_path_redirect(lock.path.parent) or _is_path_redirect(lock.path) else lock.load()
            entries = data.get("installed", {}) if isinstance(data, dict) else None
            if not isinstance(entries, dict):
                raise TypeError("Invalid installed skills index")
        except (TypeError, ValueError, OSError):
            logger.warning("Ignoring unreadable skill lock", exc_info=True)
            entries = {}
        for name, entry in entries.items():
            if not name or not isinstance(entry, dict):
                logger.warning("Ignoring invalid skill lock entry: %r", name)
                continue
            try:
                path = _resolve_lock_install_path(str(entry.get("install_path") or name), name)
            except (ValueError, OSError, RuntimeError):
                logger.warning("Ignoring unsafe skill path: %r", name)
                continue
            live_digest = _live_bundle_digest(_bundle_files(skills_root, path), name)
            if not live_digest:
                continue
            by_name[name] = {
                "name": name,
                "identifier": str(entry.get("identifier") or f"local/{name}"),
                "source": str(entry.get("source") or "local"),
                "version": live_digest[:12] or "installed",
                "digest": live_digest,
                "path": path,
            }
    if skills_root.is_dir():
        known = {item["path"] for item in by_name.values()}
        for parent in sorted(_skill_directories(skills_root)):
            if parent in known:
                continue
            md = parent / "SKILL.md"
            rel = md.relative_to(skills_root)
            if is_excluded_skill_path(rel, root=skills_root):
                continue
            files = _bundle_files(skills_root, parent)
            if not files:
                continue
            try:
                text = files["SKILL.md"].decode("utf-8-sig")
            except UnicodeDecodeError:
                continue
            fm = _parse_frontmatter(text)
            name = str(fm.get("name") or parent.name).strip()
            if name in by_name:
                continue
            digest = _live_bundle_digest(files, name)
            by_name[name] = {
                "name": name,
                "identifier": f"local/{parent.relative_to(skills_root).as_posix()}",
                "source": "local",
                "version": digest[:12],
                "digest": digest,
                "path": parent,
            }
    return by_name


def _scan_optional_entries(scope: SkillScope) -> tuple[list[dict[str, Any]], dict[str, int]]:
    entries: list[dict[str, Any]] = []
    counts = {"bundledOffline": 0, "bundledScripts": 0, "upstreamStubs": 0, "optionalTotal": 0}
    with using_scope(scope):
        opt = OptionalSkillSource()
        root = opt._optional_dir
        for skill_md in opt._local_skill_mds():
            parent = skill_md.parent
            rel_dir = parent.relative_to(root).as_posix()
            try:
                content = skill_md.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            fm = _parse_frontmatter(content)
            upstream = opt._upstream_pointer_from_content(content)
            is_upstream = upstream is not None
            rel_files = [
                f.relative_to(parent).as_posix()
                for f in sorted(parent.rglob("*"))
                if f.is_file()
            ]
            scripts = _script_files(rel_files)
            has_scripts = bool(scripts) and not is_upstream
            counts["optionalTotal"] += 1
            if is_upstream:
                counts["upstreamStubs"] += 1
                source = "community"
                tier = classify_trust_tier("community", rel_files, has_upstream_stub=True)
            else:
                if has_scripts:
                    counts["bundledScripts"] += 1
                else:
                    counts["bundledOffline"] += 1
                source = "bundled"
                tier = classify_trust_tier("bundled", rel_files)
            category = rel_dir.split("/", 1)[0] if "/" in rel_dir else "general"
            name = str(fm.get("name") or parent.name).strip()
            desc = str(fm.get("description") or "").strip()[:240]
            tags = _hermes_tags(fm)
            entries.append({
                "id": f"official/{rel_dir}",
                "name": name,
                "title": name,
                "description": desc,
                "category": category,
                "source": source,
                "origin": "official",
                "repo": upstream["repo"] if is_upstream else opt.OFFICIAL_REPO,
                "tags": tags if isinstance(tags, list) else [],
                "trustTier": tier,
                "hasScripts": has_scripts,
                "scriptFiles": scripts if has_scripts else [],
                "scriptNotice": SCRIPT_NOTICE if has_scripts else "",
                "requiresTrustConfirm": tier in ("community_privileged", "blocked"),
                "isUpstreamStub": is_upstream,
                "requires": [],
                "version": "bundled",
                "latest": "bundled",
            })
    return entries, counts


def _build_catalog(root: Path, wid: str) -> dict[str, Any]:
    scope = _scope(root, wid)
    local_only = not market_github.online(wid)
    with workspaces.catalog(root) as db:
        desk_state = market._state(db, wid)
        overrides = _read_overrides(db, wid)
        extra_methods = market_reviews.catalog(db, wid, desk_state["installed"])

    global_installed = _installed_global_map(scope)
    installed_by_id = {info["identifier"]: info for info in global_installed.values()}
    items: list[dict[str, Any]] = []

    # 1. Built-in 8 research methods + workspace personal (my-*) and reviewed GitHub (gh-*) methods
    for m in [*market_methods.catalog(), *extra_methods]:
        inst = desk_state["installed"].get(m["id"])
        is_personal = str(m["id"]).startswith("my-")
        is_gh = str(m["id"]).startswith("gh-")
        requires = list(m.get("requires", ()))
        tier = (
            classify_trust_tier("community", [], requires_tools=requires)
            if is_gh
            else "builtin"
        )
        items.append({
            "id": m["id"],
            "name": m["id"],
            "title": m["title"],
            "description": m["result"],
            "category": m["category"],
            "inputs": m.get("inputs", ""),
            "example": m.get("example", ""),
            "source": "community" if is_gh else "builtin",
            "origin": "personal" if is_personal else ("github" if is_gh else "misaka-desktop"),
            "repo": m.get("repo", ""),
            "tags": [m["category"]],
            "trustTier": tier,
            "hasScripts": False,
            "scriptFiles": [],
            "scriptNotice": "",
            "requiresTrustConfirm": is_gh or tier in ("community_privileged", "blocked"),
            "isUpstreamStub": False,
            "requires": requires,
            "installed": inst is not None,
            "enabled": bool(inst and inst.get("enabled")),
            "role": inst.get("role", "") if inst else "",
            "version": inst["version"] if inst else m["latest"],
            "latest": m["latest"],
            "digest": inst["digest"] if inst else m["hashes"][m["latest"]],
            "previous": inst.get("previous") if inst else None,
        })

    # 2. Bundled 140 optional skills (pure-text, script-bearing, upstream stubs)
    optional_entries, opt_counts = _scan_optional_entries(scope)
    seen_names: set[str] = set()
    for entry in optional_entries:
        if local_only and entry["isUpstreamStub"]:
            continue
        inst_info = installed_by_id.get(entry["id"])
        installed = inst_info is not None
        ov = overrides.get(entry["id"]) or overrides.get(entry["name"])
        enabled = bool(installed and (ov["enabled"] if ov is not None else True))
        role = ov["role"] if ov is not None else ""
        if installed:
            seen_names.add(entry["name"])
        items.append({
            **entry,
            "installed": installed,
            "enabled": enabled,
            "role": role,
            "version": inst_info["version"] if inst_info else entry["version"],
            "digest": inst_info["digest"] if inst_info else "",
        })

    # 3. Any additional community / local skills already installed in roles_root/last_order/skills/
    for name, inst_info in sorted(global_installed.items()):
        if name in seen_names:
            continue
        skill_dir: Path = inst_info["path"]
        files = _bundle_files(scope.profile / "skills", skill_dir)
        if not files:
            continue
        content = files["SKILL.md"].decode("utf-8-sig", errors="replace")
        fm = _parse_frontmatter(content)
        rel_files = sorted(files)
        scripts = _script_files(rel_files)
        has_scripts = bool(scripts)
        tier = classify_trust_tier("community", rel_files)
        skill_id = inst_info["identifier"]
        ov = overrides.get(skill_id) or overrides.get(name)
        enabled = ov["enabled"] if ov is not None else True
        items.append({
            "id": skill_id,
            "name": name,
            "title": str(fm.get("name") or name),
            "description": str(fm.get("description") or "").strip()[:240],
            "category": "community",
            "source": "community",
            "origin": inst_info["source"],
            "repo": "",
            "tags": _hermes_tags(fm) if isinstance(_hermes_tags(fm), list) else [],
            "trustTier": tier,
            "hasScripts": has_scripts,
            "scriptFiles": scripts,
            "scriptNotice": SCRIPT_NOTICE if has_scripts else "",
            "requiresTrustConfirm": tier in ("community_privileged", "blocked"),
            "isUpstreamStub": False,
            "requires": [],
            "installed": True,
            "enabled": bool(enabled),
            "role": ov["role"] if ov is not None else "",
            "version": inst_info["version"],
            "latest": inst_info["version"],
            "digest": inst_info["digest"],
        })

    categories = sorted({str(i["category"]) for i in items if i.get("category")})
    counts = {
        "builtin": len(market_methods.METHODS),
        **opt_counts,
        "installed": sum(1 for i in items if i["installed"]),
        "enabled": sum(1 for i in items if i["installed"] and i["enabled"]),
    }
    return {
        "items": items,
        "counts": counts,
        "categories": categories,
        "localOnly": local_only,
        "writeMode": write.write_mode(),
        "scope": {"workspaceId": wid, "role": "last_order", "storage": "core-role-skills"},
    }


def _search_store(root: Path, wid: str, cmd: SearchBody) -> dict[str, Any]:
    catalog = _build_catalog(root, wid)
    local_only = catalog["localOnly"]
    q = cmd.query.strip().lower()
    src_filter = (cmd.source or "all").strip().lower()
    cat_filter = (cmd.category or "").strip().lower()

    matched: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for item in catalog["items"]:
        if src_filter != "all" and item["source"] != src_filter:
            continue
        if cat_filter and str(item.get("category", "")).lower() != cat_filter:
            continue
        haystack = " ".join([
            str(item.get("id", "")),
            str(item.get("title", "")),
            str(item.get("name", "")),
            str(item.get("description", "")),
            str(item.get("category", "")),
            " ".join(str(t) for t in item.get("tags") or []),
        ]).lower()
        if q and q not in haystack:
            continue
        matched.append(item)
        seen_ids.add(item["id"])

    online_blocked = False
    timed_out: list[str] = []
    if cmd.online:
        if local_only:
            online_blocked = True
        else:
            scope = _scope(root, wid)
            with using_scope(scope):
                router = create_source_router()
                remote_results, _, timed_out = parallel_search_sources(
                    router,
                    cmd.query.strip(),
                    source_filter="all" if src_filter in ("all", "community") else src_filter,
                    overall_timeout=15,
                )
            for meta in remote_results:
                ident = getattr(meta, "identifier", "") or ""
                if not ident or ident in seen_ids:
                    continue
                seen_ids.add(ident)
                matched.append({
                    "id": ident,
                    "name": getattr(meta, "name", ident.rsplit("/", 1)[-1]),
                    "title": getattr(meta, "name", ident.rsplit("/", 1)[-1]),
                    "description": str(getattr(meta, "description", "") or "")[:240],
                    "category": "community",
                    "source": "community",
                    "origin": getattr(meta, "source", "community"),
                    "repo": getattr(meta, "repo", "") or "",
                    "tags": list(getattr(meta, "tags", []) or []),
                    "trustTier": "community_text_only",
                    "hasScripts": False,
                    "scriptFiles": [],
                    "scriptNotice": "",
                    "requiresTrustConfirm": False,
                    "isUpstreamStub": False,
                    "requires": [],
                    "installed": False,
                    "enabled": False,
                    "role": "",
                    "version": "remote",
                    "latest": "remote",
                    "digest": "",
                })
                if len(matched) >= cmd.limit:
                    break

    return {
        "items": matched[: cmd.limit],
        "onlineBlocked": online_blocked,
        "timedOut": timed_out,
        "localOnly": local_only,
    }


def _resolve_optional_local_dir(scope: SkillScope, identifier: str) -> tuple[Path | None, bool, dict[str, str] | None]:
    """Check if identifier corresponds to a local optional-skills directory without hitting the network."""
    with using_scope(scope):
        opt = OptionalSkillSource()
        rel = opt._rel(identifier)
        root = opt._optional_dir.resolve()
        try:
            candidate = (root / rel).resolve()
            if not candidate.is_relative_to(root):
                return None, False, None
        except (OSError, ValueError):
            return None, False, None
        skill_dir = candidate if (candidate / "SKILL.md").is_file() else opt._find_skill_dir(rel.rsplit("/", 1)[-1])
        if skill_dir is None or not (skill_dir / "SKILL.md").is_file():
            return None, False, None
        text = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
        upstream = opt._upstream_pointer_from_content(text)
        return skill_dir, upstream is not None, upstream


def _load_installed_bundle(scope: SkillScope, identifier: str) -> tuple[SkillBundle, Literal["bundled", "community"]] | None:
    global_map = _installed_global_map(scope)
    target = next(
        (info for info in global_map.values() if info["identifier"] == identifier or info["name"] == identifier),
        None,
    )
    if target is None:
        return None
    skill_dir: Path = target["path"]
    files = _bundle_files(scope.profile / "skills", skill_dir)
    if not files:
        return None
    kind: Literal["bundled", "community"] = "bundled" if target["source"] == "official" else "community"
    bundle = SkillBundle(
        name=target["name"],
        files=files,
        source=target["source"],
        identifier=target["identifier"],
        trust_level="builtin" if kind == "bundled" else "community",
    )
    return bundle, kind


def _load_bundle_for_inspect(
    root: Path, wid: str, identifier: str, *, allow_network: bool
) -> tuple[SkillBundle, Literal["bundled", "community"], bool]:
    scope = _scope(root, wid)
    if identifier.startswith("local/"):
        installed = _load_installed_bundle(scope, identifier)
        if installed is None:
            raise HTTPException(404, "本机技能目录中未找到该技能。")
        return installed[0], installed[1], False

    if identifier.startswith("official/"):
        skill_dir, is_upstream, _upstream = _resolve_optional_local_dir(scope, identifier)
        if skill_dir is not None and not is_upstream:
            with using_scope(scope):
                opt = OptionalSkillSource()
                rel_id = skill_dir.resolve().relative_to(opt._optional_dir.resolve()).as_posix()
                files: dict[str, bytes] = {}
                for f in sorted(skill_dir.rglob("*")):
                    if f.is_file():
                        files[f.relative_to(skill_dir).as_posix()] = f.read_bytes()
                bundle = opt._bundle(rel_id, files)
                return bundle, "bundled", False
        if is_upstream and not allow_network:
            raise HTTPException(403, "仅本机模式已阻止拉取外部上游技能。")
        if not allow_network:
            installed = _load_installed_bundle(scope, identifier)
            if installed is not None:
                return installed[0], installed[1], False
            raise HTTPException(403, "仅本机模式已阻止联网获取技能。")
        try:
            with using_scope(scope):
                bundle = distribution._fetch(identifier, create_source_router())
                return bundle, "community", True
        except ValueError as exc:
            raise HTTPException(404, f"未找到该技能包：{exc}") from None

    if not allow_network:
        installed = _load_installed_bundle(scope, identifier)
        if installed is not None:
            return installed[0], installed[1], False
        raise HTTPException(403, "仅本机模式已阻止联网获取社区技能。")
    try:
        with using_scope(scope):
            bundle = distribution._fetch(identifier, create_source_router())
            return bundle, "community", False
    except ValueError as exc:
        installed = _load_installed_bundle(scope, identifier)
        if installed is not None:
            return installed[0], installed[1], False
        raise HTTPException(404, f"未找到该技能包：{exc}") from None


def _inspect_item(root: Path, wid: str, identifier: str) -> tuple[dict[str, Any], SkillBundle | None]:
    local_only = not market_github.online(wid)
    if identifier in market_methods.METHODS:
        item, text, digest = market_methods.package(identifier, market_methods.LATEST)
        return (
            {
                "id": identifier,
                "name": identifier,
                "title": item.title,
                "description": item.result,
                "source": "builtin",
                "trustTier": "builtin",
                "digest": digest,
                "scanVerdict": "safe",
                "findings": [],
                "files": ["SKILL.md"],
                "hasScripts": False,
                "scriptFiles": [],
                "scriptNotice": "",
                "requiresTrustConfirm": False,
                "isUpstreamStub": False,
                "preview": text,
                "requires": [],
            },
            None,
        )
    if market_reviews.external(identifier):
        with workspaces.catalog(root) as db:
            desk_state = market._state(db, wid)
            inst = desk_state["installed"].get(identifier)
            extra = next(
                (m for m in market_reviews.catalog(db, wid, desk_state["installed"]) if m["id"] == identifier),
                None,
            )
            ver = inst["version"] if inst else (extra["latest"] if extra else "")
            if not ver:
                market_reviews._schema(db)
                row = db.execute(
                    "SELECT version FROM desk_skill_reviews WHERE workspace=? AND id=? ORDER BY rowid DESC LIMIT 1",
                    (wid, identifier),
                ).fetchone()
                if not row:
                    raise HTTPException(404, "未找到该方法的预览或安装版本。")
                ver = str(row[0])
            entry = market_reviews.lookup(db, wid, identifier, ver, review=True)
            item, text, digest = market_reviews.package(db, wid, identifier, ver, review=True)
        is_personal = identifier.startswith("my-")
        requires = list(getattr(item, "requires", ()))
        tier = (
            "builtin"
            if is_personal
            else classify_trust_tier("community", [], requires_tools=requires)
        )
        return (
            {
                "id": identifier,
                "name": identifier,
                "title": item.title,
                "description": str(entry.get("result") or ""),
                "source": "builtin" if is_personal else "community",
                "trustTier": tier,
                "digest": digest,
                "scanVerdict": "safe",
                "findings": [],
                "files": ["SKILL.md"],
                "hasScripts": False,
                "scriptFiles": [],
                "scriptNotice": "",
                "requiresTrustConfirm": (not is_personal) or tier in ("community_privileged", "blocked"),
                "isUpstreamStub": False,
                "preview": text,
                "requires": requires,
            },
            None,
        )

    scope = _scope(root, wid)
    bundle, kind, is_upstream = _load_bundle_for_inspect(
        root, wid, identifier, allow_network=not local_only
    )
    rel_files = sorted(bundle.files.keys())
    scripts = _script_files(rel_files)
    has_scripts = bool(scripts)
    digest = bundle_content_hash(bundle)

    try:
        with tempfile.TemporaryDirectory() as tmp, using_scope(replace(scope, storage=Path(tmp))):
            stage = quarantine_bundle(bundle)
            label = (
                "official"
                if bundle.source == "official" and bundle.trust_level == "builtin"
                else bundle.metadata.get("repo") or bundle.trust_level
            )
            scan = guard.scan_skill(stage, source=label, honor_ignore=False)
    except ValueError as exc:
        raise HTTPException(400, f"技能包格式不合法：{exc}") from None

    tier = classify_trust_tier(
        kind,
        rel_files,
        requires_tools=(),
        scan_verdict=scan.verdict,
        has_upstream_stub=is_upstream,
    )
    skill_md_raw = bundle.files.get("SKILL.md", b"")
    skill_md_text = (
        skill_md_raw.decode("utf-8", errors="replace")
        if isinstance(skill_md_raw, bytes)
        else str(skill_md_raw)
    )
    fm = _parse_frontmatter(skill_md_text)
    findings = [
        {
            "patternId": f.pattern_id,
            "severity": f.severity,
            "category": f.category,
            "file": f.file,
            "line": f.line,
            "description": f.description,
        }
        for f in (scan.findings or [])
    ]
    return (
        {
            "id": bundle.identifier,
            "name": bundle.name,
            "title": str(fm.get("name") or bundle.name),
            "description": str(fm.get("description") or "").strip()[:300],
            "source": "community" if (kind == "community" or is_upstream) else "bundled",
            "trustTier": tier,
            "digest": digest,
            "scanVerdict": scan.verdict,
            "scanSummary": scan.summary,
            "findings": findings,
            "files": rel_files,
            "hasScripts": has_scripts,
            "scriptFiles": scripts,
            "scriptNotice": SCRIPT_NOTICE if has_scripts else "",
            "requiresTrustConfirm": tier in ("community_privileged", "blocked"),
            "isUpstreamStub": is_upstream,
            "preview": skill_md_text[:12000],
            "requires": [],
        },
        bundle,
    )


def _install_item(root: Path, wid: str, cmd: InstallBody) -> dict[str, Any]:
    # Built-in 8 study methods + workspace personal (my-*) / reviewed GitHub (gh-*) methods
    if cmd.id in market_methods.METHODS or market_reviews.external(cmd.id):
        is_external = market_reviews.external(cmd.id)
        is_github = cmd.id.startswith("gh-")
        with workspaces.catalog(root) as db:
            state = market._state(db, wid)
            inst = state["installed"].get(cmd.id)
            ext_version = cmd.version
            ext_digest = cmd.digest or None
            if is_external and cmd.action in ("install", "update", "rollback"):
                if cmd.action == "rollback":
                    if not ext_version:
                        ext_version = inst.get("previous") if inst else None
                    if not ext_version:
                        raise HTTPException(409, "可回退的版本已变化，请重新查看。")
                elif not ext_version:
                    extra = next(
                        (m for m in market_reviews.catalog(db, wid, state["installed"]) if m["id"] == cmd.id),
                        None,
                    )
                    ext_version = extra["latest"] if extra else None
                    if not ext_version:
                        market_reviews._schema(db)
                        row = db.execute(
                            "SELECT version FROM desk_skill_reviews WHERE workspace=? AND id=? ORDER BY rowid DESC LIMIT 1",
                            (wid, cmd.id),
                        ).fetchone()
                        ext_version = str(row[0]) if row else None
                if not ext_version:
                    raise HTTPException(409, "找不到可安装的版本，请重新预览。")
                _, _, pkg_digest = market_reviews.package(db, wid, cmd.id, ext_version, review=True)
                if is_github:
                    if not cmd.trustConfirmed or not ext_digest or ext_digest != pkg_digest:
                        raise HTTPException(409, "请核对当前预览中的内容和所需权限，再确认安装。")
                else:
                    if ext_digest and ext_digest != pkg_digest:
                        raise HTTPException(409, "方法内容已变更，请重新预览后再安装。")
                    ext_digest = pkg_digest
        change = market.Change(
            revision=state["revision"],
            action=cmd.action,
            id=cmd.id,
            version=ext_version,
            role=cmd.role,
            digest=ext_digest,
            reviewed=bool(is_external and (not is_github or cmd.trustConfirmed)),
        )
        result = market._snapshot(root, wid, change)
        inst = result["installed"].get(cmd.id)
        if cmd.action == "install" and is_external and inst is not None and not inst.get("enabled"):
            result = market._snapshot(
                root,
                wid,
                market.Change(revision=result["revision"], action="enable", id=cmd.id),
            )
            inst = result["installed"].get(cmd.id)
        return {
            "id": cmd.id,
            "installed": inst is not None,
            "enabled": bool(inst and inst.get("enabled")),
            "version": inst["version"] if inst else None,
            "digest": inst["digest"] if inst else "",
            "ledgerId": f"builtin:{result['revision']}",
        }

    scope = _scope(root, wid)
    decision, reason = write.evaluate_gate(actor="user_store")
    if decision == "off":
        raise HTTPException(403, reason)

    if cmd.action == "rollback":
        raise HTTPException(409, "社区与随包技能暂不支持直接回退版本，请在高级运维中通过备份恢复。")

    if cmd.action == "remove":
        global_map = _installed_global_map(scope)
        target_info = next(
            (info for info in global_map.values() if info["identifier"] == cmd.id or info["name"] == cmd.id),
            None,
        )
        if target_info is not None:
            res = distribution.execute(
                "hub-uninstall",
                target_info["name"],
                scope=scope,
                actor="user_store",
            )
            if not res.get("success"):
                raise HTTPException(409, str(res.get("error") or "移除技能失败。"))
        with workspaces.catalog(root) as db:
            _delete_override(db, wid, cmd.id)
            if target_info:
                _delete_override(db, wid, target_info["name"])
                _delete_override(db, wid, target_info["identifier"])
        return {"id": cmd.id, "installed": False, "enabled": False, "ledgerId": res.get("ledger_id") if target_info else ""}

    inspected, bundle = _inspect_item(root, wid, cmd.id)
    assert bundle is not None

    if inspected["trustTier"] == "blocked":
        raise HTTPException(403, "安全扫描判定该技能存在高危风险，已禁止安装。")

    if inspected["requiresTrustConfirm"] and (
        not cmd.trustConfirmed or not cmd.digest or cmd.digest != inspected["digest"]
    ):
        exc = HTTPException(409, "安装前需核对权限摘要并明确确认信任。")
        exc.fields = {
            "requiresTrustConfirm": True,
            "digest": inspected["digest"],
            "trustTier": inspected["trustTier"],
            "hasScripts": inspected["hasScripts"],
            "scriptFiles": inspected["scriptFiles"],
            "scriptNotice": inspected["scriptNotice"],
        }
        raise exc

    global_map = _installed_global_map(scope)
    existing = global_map.get(bundle.name)
    if existing and existing["identifier"] != bundle.identifier:
        raise HTTPException(409, "已存在其他来源的同名技能，请先核对来源。")
    if existing and cmd.action == "install" and existing["digest"] != inspected["digest"]:
        raise HTTPException(409, "已安装同源技能的不同版本，请核对后选择更新。")
    already_installed = existing is not None
    ledger_id = ""
    if not already_installed or cmd.action == "update":
        op = "hub-update" if (cmd.action == "update" and already_installed) else "hub-install"
        target_arg = bundle.name if op == "hub-update" else bundle.identifier
        res = distribution.execute(
            op,
            target_arg,
            scope=scope,
            actor="user_store",
            scan_confirmed=bool(inspected["requiresTrustConfirm"] and cmd.trustConfirmed),
            bundle=bundle,
        )
        if not res.get("success"):
            raise HTTPException(409, str(res.get("error") or res.get("message") or "安装技能失败。"))
        ledger_id = str(res.get("ledger_id") or "")
    else:
        ledger_id = "already-installed"

    with workspaces.catalog(root) as db:
        _save_override(db, wid, bundle.identifier, True, cmd.role)
        _save_override(db, wid, bundle.name, True, cmd.role)

    return {
        "id": bundle.identifier,
        "name": bundle.name,
        "installed": True,
        "enabled": True,
        "trustTier": inspected["trustTier"],
        "hasScripts": inspected["hasScripts"],
        "scriptNotice": inspected["scriptNotice"],
        "digest": inspected["digest"],
        "ledgerId": ledger_id,
    }


def _toggle_item(root: Path, wid: str, cmd: ToggleBody) -> dict[str, Any]:
    if cmd.id in market_methods.METHODS or market_reviews.external(cmd.id):
        with workspaces.catalog(root) as db:
            state = market._state(db, wid)
        inst = state["installed"].get(cmd.id)
        if inst is None:
            if not cmd.enabled:
                return {"id": cmd.id, "enabled": False, "role": ""}
            change = market.Change(revision=state["revision"], action="install", id=cmd.id, role=cmd.role or "")
        else:
            action = "enable" if cmd.enabled else "disable"
            change = market.Change(revision=state["revision"], action=action, id=cmd.id)
        result = market._snapshot(root, wid, change)
        if cmd.role is not None and result["installed"].get(cmd.id):
            restrict = market.Change(
                revision=result["revision"], action="restrict", id=cmd.id, role=cmd.role
            )
            result = market._snapshot(root, wid, restrict)
        final = result["installed"].get(cmd.id)
        return {
            "id": cmd.id,
            "enabled": bool(final and final.get("enabled")),
            "role": final.get("role", "") if final else "",
        }

    scope = _scope(root, wid)
    global_map = _installed_global_map(scope)
    target = next(
        (info for info in global_map.values() if info["identifier"] == cmd.id or info["name"] == cmd.id),
        None,
    )
    if target is None:
        raise HTTPException(404, "全局技能目录中未找到该技能，可能已在其他项目中移除。")
    with workspaces.catalog(root) as db:
        prev = _read_overrides(db, wid).get(target["identifier"]) or _read_overrides(db, wid).get(target["name"])
        role = cmd.role if cmd.role is not None else (prev["role"] if prev else "")
        _save_override(db, wid, target["identifier"], cmd.enabled, role)
        _save_override(db, wid, target["name"], cmd.enabled, role)
    return {"id": target["identifier"], "enabled": cmd.enabled, "role": role}


def _list_taps(root: Path, wid: str) -> dict[str, Any]:
    scope = _scope(root, wid)
    with using_scope(scope):
        taps = TapsManager().list_taps()
    return {"taps": taps}


def _add_tap(root: Path, wid: str, cmd: TapAddBody) -> dict[str, Any]:
    skills_api._validate_tap(cmd.repo, cmd.path)
    scope = _scope(root, wid)
    res = distribution.execute("tap-add", cmd.repo, scope=scope, actor="user_store", category=cmd.path)
    if not res.get("success"):
        raise HTTPException(409, str(res.get("error") or "添加源失败。"))
    return _list_taps(root, wid)


def _remove_tap(root: Path, wid: str, cmd: TapDeleteBody) -> dict[str, Any]:
    skills_api._validate_tap(cmd.repo, "skills/")
    scope = _scope(root, wid)
    res = distribution.execute("tap-remove", cmd.repo, scope=scope, actor="user_store")
    if not res.get("success"):
        raise HTTPException(409, str(res.get("error") or "移除源失败。"))
    return _list_taps(root, wid)


def resolve_workspace_skill_instructions(
    root: Path, wid: str, choices: list[dict[str, Any]], question: str = ""
) -> tuple[str, list[str]]:
    """Resolve enabled text instructions for both built-in methods and installed global skills.

    Returns ``(combined_instruction_text, warnings_for_missing_or_disabled_skills)``.
    Stale skill IDs (for example a global skill removed via CLI) are gracefully skipped
    instead of throwing 500 or blocking the chat turn.
    """
    if not choices:
        return "", []
    scope = _scope(root, wid)
    global_map = _installed_global_map(scope)
    with closing(sqlite3.connect(root / "workspaces.db")) as db:
        db.execute("PRAGMA query_only=ON")
        overrides = _read_overrides(db, wid)

    builtin_choices = []
    global_choices = []
    for raw in choices:
        cid = str(raw.get("id") or "")
        if cid in market_methods.METHODS or cid.startswith(("gh-", "my-")):
            builtin_choices.append(raw)
        else:
            global_choices.append(raw)

    sections: list[str] = []
    warnings: list[str] = []
    if builtin_choices:
        text = market.chat_instructions(root, wid, builtin_choices, question)
        if text:
            sections.append(text)

    used: set[str] = set()
    for raw in global_choices:
        cid = str(raw.get("id") or "").strip()
        if not cid or cid in used or len(used) >= 4:
            continue
        used.add(cid)
        target = next(
            (info for info in global_map.values() if info["identifier"] == cid or info["name"] == cid),
            None,
        )
        if target is None:
            warnings.append(f"已忽略不可用的全局技能「{cid}」（磁盘目录不存在或已被移除）。")
            continue
        ov = overrides.get(target["identifier"]) or overrides.get(target["name"])
        if ov is not None and not ov["enabled"]:
            warnings.append(f"技能「{target['name']}」在当前项目已停用，未注入本轮对话。")
            continue
        expected_role = str(raw.get("role") or "总管")
        if ov and ov.get("role") and ov["role"] != expected_role:
            warnings.append(f"技能「{target['name']}」限定成员「{ov['role']}」，未注入当前「{expected_role}」对话。")
            continue
        expected_digest = str(raw.get("digest") or "").strip()
        files = _bundle_files(scope.profile / "skills", target["path"])
        if not expected_digest or expected_digest != _live_bundle_digest(files, target["name"]):
            warnings.append(f"技能「{target['name']}」版本摘要已变更，已跳过旧版本引用。")
            continue
        try:
            body = _strip_frontmatter(files["SKILL.md"].decode("utf-8-sig"))
        except UnicodeDecodeError:
            warnings.append(f"无法读取技能「{target['name']}」，已跳过。")
            continue
        if body:
            sections.append(
                f"技能指导：{target['name']}（仅文字指导，不得绕过桌面端无 Shell 沙箱）\n{body[:12000]}"
            )
    return "\n\n".join(sections), warnings


def resolve_desk_global_skill(
    root: Path, wid: str, method_id: str, role: str, expected_digest: str | None = None
) -> tuple[str, str, str, str]:
    """Resolve an installed, workspace-enabled global skill for ResearchDesk plans.

    Returns ``(title, instruction_text, digest, grant_key)``. Raises HTTP 409 if the
    skill was removed, disabled in this workspace, or restricted to a different member.
    """
    scope = _scope(root, wid)
    global_map = _installed_global_map(scope)
    target = next(
        (info for info in global_map.values() if info["identifier"] == method_id or info["name"] == method_id),
        None,
    )
    if target is None:
        raise HTTPException(409, "所选全局技能已被移除，请重新核对研究方法。")
    with closing(sqlite3.connect(root / "workspaces.db")) as db:
        db.execute("PRAGMA query_only=ON")
        overrides = _read_overrides(db, wid)
    ov = overrides.get(target["identifier"]) or overrides.get(target["name"])
    if ov is not None and not ov["enabled"]:
        raise HTTPException(409, "研究方法已在当前项目停用，请重新核对计划。")
    if ov and ov.get("role") and ov["role"] != role:
        raise HTTPException(409, "研究方法不适用于该成员，请重新核对计划。")
    files = _bundle_files(scope.profile / "skills", target["path"])
    digest = _live_bundle_digest(files, target["name"])
    if not expected_digest or expected_digest != digest:
        raise HTTPException(409, "全局技能内容已更新，请重新选择版本。")
    try:
        body = _strip_frontmatter(files["SKILL.md"].decode("utf-8-sig"))
    except UnicodeDecodeError:
        raise HTTPException(409, "无法读取技能内容，请重新安装。") from None
    # Keep pre-migration plans valid until their first grant change.
    grant = (ov or {}).get("grant") or hashlib.sha256(
        f"{wid}:{target['identifier']}:{digest}:{ov.get('role', '') if ov else ''}".encode()
    ).hexdigest()[:32]
    instruction = f"技能指导：{target['name']}（仅文字指导，不得绕过桌面端无 Shell 沙箱）\n{body[:12000]}"
    return target["name"], instruction, digest, grant


def _json_post(model_cls, handler):
    async def endpoint(request: Request):
        cmd = model_cls.model_validate(await request.json())
        data = await asyncio.to_thread(handler, request.app.state.root, request.path_params["id"], cmd)
        return JSONResponse(data)

    return endpoint


async def _get_catalog(request: Request):
    data = await asyncio.to_thread(_build_catalog, request.app.state.root, request.path_params["id"])
    return JSONResponse(data)


async def _post_inspect(request: Request):
    cmd = InspectBody.model_validate(await request.json())
    data, _ = await asyncio.to_thread(_inspect_item, request.app.state.root, request.path_params["id"], cmd.id)
    return JSONResponse(data)


_post_search = _json_post(SearchBody, _search_store)
_post_install = _json_post(InstallBody, _install_item)
_post_toggle = _json_post(ToggleBody, _toggle_item)


async def _taps(request: Request):
    wid = request.path_params["id"]
    if request.method == "GET":
        data = await asyncio.to_thread(_list_taps, request.app.state.root, wid)
    elif request.method == "POST":
        cmd = TapAddBody.model_validate(await request.json())
        data = await asyncio.to_thread(_add_tap, request.app.state.root, wid, cmd)
    else:
        cmd = TapDeleteBody.model_validate(await request.json())
        data = await asyncio.to_thread(_remove_tap, request.app.state.root, wid, cmd)
    return JSONResponse(data)


async def _mcp_registry(request: Request):
    from . import mcp_registry

    wid = request.path_params["id"]
    workspaces.workspace_path(request.app.state.root, wid)
    q = request.query_params.get("q", "")
    transport = request.query_params.get("transport", "")
    data = await asyncio.to_thread(mcp_registry.list_registry, wid, q=q, transport=transport)
    return JSONResponse(data)


routes = [
    Route(BASE + "/catalog", _get_catalog, methods=["GET"]),
    Route(BASE + "/search", _post_search, methods=["POST"]),
    Route(BASE + "/inspect", _post_inspect, methods=["POST"]),
    Route(BASE + "/install", _post_install, methods=["POST"]),
    Route(BASE + "/toggle", _post_toggle, methods=["POST"]),
    Route(BASE + "/taps", _taps, methods=["GET", "POST", "DELETE"]),
    Route(BASE + "/mcp-registry", _mcp_registry, methods=["GET"]),
]
