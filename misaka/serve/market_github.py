"""Anonymous, read-only discovery. A preview never executes or checks out a repository."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import time
from datetime import UTC, datetime
from pathlib import PurePosixPath
from urllib.parse import quote, unquote, urlsplit

import httpx
from starlette.exceptions import HTTPException

from misaka.core.skills.vendor.skills_hub_models import _referenced_support_paths

from . import preferences

# Only this public list is contacted automatically. No project terms or browsing history.
SEEDS = (
    (
        "smirik/psy-qm-skills",
        "skills/codebook-construct",
        "质性研究编码本",
        "社会科学",
        "归纳与演绎编码、访谈分类、内容分析",
    ),
    (
        "ZhuXingcai/HumLit-Skills",
        "",
        "人文文献研究",
        "历史与文学",
        "文献检索、史料引用和综述。包含脚本，须检查依赖",
    ),
    (
        "roohe/agentic-super-skills",
        "skills_library/alterlab-digital-humanities",
        "数字人文方法",
        "历史与文学",
        "语料分析、数字档案和文学风格研究。请核查所需的计算工具。",
    ),
    (
        "shuangchenfinance/research-skills",
        "skills/econ-write",
        "经济学论文写作",
        "经济与写作",
        "梳理论证、组织实证结果和修改全文。",
    ),
    (
        "Hronrad/qualitative-research-coding-skill",
        "",
        "访谈与田野编码",
        "社会科学",
        "访谈、观察记录与扎根理论。须检查脚本依赖",
    ),
    (
        "jarvisluk/thematic-analysis-skill",
        "",
        "主题分析",
        "社会科学",
        "从访谈记录和开放式回答中提取主题",
    ),
)

REPO = re.compile(r"[a-zA-Z0-9][\w-]{0,38}/[\w.-]{1,100}", re.ASCII)
SHA = re.compile(r"[a-f0-9]{40}")
MAX_BODY = 4_000_000
MAX_SKILL = 320_000
MAX_FILES = 16
_RETRY_AT = 0


def online(wid):
    return os.getenv("MISAKA_OFFLINE", "").lower() not in (
        "1",
        "true",
        "yes",
        "on",
    ) and not preferences.no_external(wid)


def get(wid, path, **params):
    global _RETRY_AT
    if not online(wid):
        raise HTTPException(403, "仅本机模式，已停止联网。")
    now = time.time()
    if now < _RETRY_AT:
        raise HTTPException(429, "GitHub 查询额度已用完，稍后可再试。")
    try:
        with httpx.stream(
            "GET",
            "https://api.github.com" + path,
            params=params,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": "Misaka-Desktop",
            },
            timeout=5,
            trust_env=False,
            follow_redirects=False,
        ) as res:
            if res.status_code == 429 or (
                res.status_code == 403
                and (
                    res.headers.get("X-RateLimit-Remaining") == "0"
                    or "Retry-After" in res.headers
                )
            ):
                retry = res.headers.get("Retry-After", "")
                reset = res.headers.get("X-RateLimit-Reset", "")
                until = (
                    now + int(retry)
                    if retry.isdigit()
                    else int(reset)
                    if reset.isdigit()
                    else now + 60
                )
                _RETRY_AT = min(now + 3600, max(now + 1, until))
                raise HTTPException(429, "GitHub 访问受限，请稍后重试。")
            if res.status_code == 404:
                raise HTTPException(404, "未找到公开仓库或版本，请核对链接。")
            if res.status_code != 200:
                raise HTTPException(503, "GitHub 暂不可用，仍可使用本机目录。")
            raw = bytearray()
            for chunk in res.iter_bytes(chunk_size=64_000):
                raw.extend(chunk)
                if len(raw) > MAX_BODY or time.time() - now > 12:
                    raise HTTPException(
                        413, "GitHub 返回过大或过慢，请选择更小的仓库。"
                    )
            result = json.loads(raw)
            if not isinstance(result, dict):
                raise TypeError()
            return result
    except (httpx.HTTPError, TypeError, ValueError, RecursionError):
        raise HTTPException(503, "无法取得 GitHub 资料，仍可使用本机目录。") from None


def retry_time():
    return (
        datetime.fromtimestamp(_RETRY_AT, UTC).isoformat()
        if _RETRY_AT > time.time()
        else None
    )


def skill_id(repo, folder):
    return (
        "gh-" + hashlib.sha256((repo.lower() + "/" + folder).encode()).hexdigest()[:32]
    )


def location(repo, folder, ref=""):
    return f"https://github.com/{repo}" + (
        f"/tree/{quote(ref or 'HEAD')}/{quote(folder)}" if ref or folder else ""
    )


def parse(location):
    try:
        url = urlsplit(
            location if "://" in location else "https://github.com/" + location
        )
        if url.scheme != "https" or url.netloc.lower() != "github.com" or url.query:
            raise ValueError()
        parts = unquote(url.path.strip("/")).split("/")
        repo = "/".join(parts[:2])
        if not REPO.fullmatch(repo) or any(
            not p or p in (".", "..") or re.search(r"[\x00-\x1f\\?#]", p) for p in parts
        ):
            raise ValueError()
        ref = ""
        if len(parts) > 2:
            if (
                len(parts) < 4
                or parts[2] not in ("tree", "blob")
                or not re.fullmatch(r"[\w.-]{1,100}", parts[3])
            ):
                raise ValueError()
            ref = parts[3]
        sub = parts[4:]
        if sub and sub[-1] == "SKILL.md":
            sub = sub[:-1]
        return repo, "/".join(sub), ref
    except ValueError:
        raise HTTPException(
            400, "请填写公开 GitHub 仓库、技能目录或 SKILL.md 链接。"
        ) from None


def metadata(wid, repo):
    if not REPO.fullmatch(repo):
        raise HTTPException(400, "仓库名称无效。")
    detail = get(wid, "/repos/" + repo)
    if (
        detail.get("private")
        or detail.get("archived")
        or str(detail.get("full_name", "")).lower() != repo.lower()
    ):
        raise HTTPException(409, "仓库不再公开、已归档或已改名。请重新核对来源。")
    license_data = detail.get("license")
    return {
        "license": str(license_data.get("spdx_id") or "未知")[:72]
        if isinstance(license_data, dict)
        else "未知",
        "stars": detail.get("stargazers_count")
        if isinstance(detail.get("stargazers_count"), int)
        else None,
        "pushed": str(detail.get("pushed_at") or "")[:25],
        "branch": str(detail.get("default_branch") or "HEAD")[:160],
    }


def _tree(wid, repo, ref):
    root = "/repos/" + repo
    commit = (
        ref
        if SHA.fullmatch(ref)
        else get(wid, root + "/commits/" + quote(ref, safe="")).get("sha")
    )
    if not isinstance(commit, str) or not SHA.fullmatch(commit):
        raise HTTPException(409, "无法确定来源版本。")
    result = get(wid, root + "/git/trees/" + commit, recursive="1")
    if result.get("truncated") or not isinstance(result.get("tree"), list):
        raise HTTPException(409, "仓库索引不完整，无法核对依赖。")
    files = {
        r["path"]: r
        for r in result["tree"]
        if isinstance(r, dict) and isinstance(r.get("path"), str)
    }
    return commit, files


def _blob(wid, repo, entry, remaining):
    sha = entry.get("sha")
    if (
        entry.get("mode") not in ("100644", "100755")
        or entry.get("type") != "blob"
        or not isinstance(sha, str)
        or not SHA.fullmatch(sha)
    ):
        raise HTTPException(409, "引用的文件不是普通文本文件。")
    n = entry.get("size")
    if not isinstance(n, int) or not 0 < n <= remaining:
        raise HTTPException(413, "方法文字或参考文件超出本版容量。")
    body = get(wid, f"/repos/{repo}/git/blobs/{sha}")
    try:
        if body.get("encoding") != "base64" or not isinstance(body.get("content"), str):
            raise ValueError()
        b = base64.b64decode(body["content"].replace("\n", ""), validate=True)
        raw_sha = hashlib.sha1(b"blob " + str(len(b)).encode() + b"\0" + b).hexdigest()
        if n != len(b) or raw_sha != sha or b"\0" in b:
            raise ValueError()
        return b.decode("utf-8-sig")
    except (ValueError, binascii.Error):
        raise HTTPException(409, "GitHub 文件不是可校验的 UTF-8 文本。") from None


def _folders(tree):
    return [k.rpartition("/")[0] for k in tree if k.rpartition("/")[2] == "SKILL.md"]


def candidate(repo, folder, info=None):
    return {
        "id": skill_id(repo, folder),
        "repo": repo,
        "folder": folder,
        "location": location(repo, folder),
        "title": folder.rsplit("/", 1)[-1] or repo.split("/")[-1],
        "category": "GitHub",
        "result": "打开查看方法与依赖",
        **(info or {}),
    }


def search(wid, q):
    result = get(
        wid,
        "/search/repositories",
        q=q + ' "SKILL.md" in:name,description,readme is:public archived:false',
        per_page=4,
    )
    entries = []
    warning = "部分 GitHub 结果尚未返回。" if result.get("incomplete_results") else ""
    for item in (result.get("items") or [])[:4]:
        repo = item.get("full_name") if isinstance(item, dict) else None
        if not isinstance(repo, str) or not REPO.fullmatch(repo):
            continue
        try:
            _, tree = _tree(wid, repo, "HEAD")
        except HTTPException as e:
            warning = e.detail
            if e.status_code in (403, 429):
                break
            continue
        folders = sorted(_folders(tree), key=lambda d: q.casefold() not in d.casefold())
        entries.extend(candidate(repo, f) for f in folders[:8])
    return entries, warning


def prose(text):
    # Generator comments and vendoring notices belong to the maintainer. They are still
    # scanned, previewed, and hashed verbatim. Strip the complete line before model use.
    text = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)
    return "\n".join(
        line
        for line in text.splitlines()
        if not re.search(
            r"vendored copy .*regenerated by .scripts/[^ ]+ sync", line, re.IGNORECASE
        )
    )


def preview(wid, uri):
    repo, folder, ref = parse(uri)
    info = metadata(wid, repo)
    ref = ref if ref and ref != "HEAD" else info["branch"]
    commit, tree = _tree(wid, repo, ref)
    if not folder and "SKILL.md" not in tree:
        folders = _folders(tree)
        if not folders:
            raise HTTPException(404, "这个仓库没有可识别的 SKILL.md。")
        if len(folders) > 1:
            return {
                "choices": [
                    {**candidate(repo, p), "location": location(repo, p, ref)}
                    for p in folders[:100]
                ]
            }
        folder = folders[0]
    prefix = folder + "/" if folder else ""
    if prefix + "SKILL.md" not in tree:
        raise HTTPException(404, "该目录没有 SKILL.md，请选择具体的技能目录。")
    # Check content-specific notices at the exact same commit. They can differ
    # from GitHub's repository-wide license (which may only cover code).
    owner = repo.split("/")[0]
    notices = {}
    blocked = []
    roots = list(dict.fromkeys([prefix, ""]))
    for base in roots:
        paths = [
            base + n
            for n in (
                "LICENSE-docs.md",
                "LICENSE-content.md",
                "LICENSE-docs.txt",
                "LICENSE-docs",
            )
        ]
        if base:
            paths += [base + n for n in ("LICENSE", "LICENSE.md", "LICENSE.txt")]
        for path in paths:
            if path not in tree:
                continue
            text = _blob(wid, repo, tree[path], 48000)
            notices[path] = text
            spdx = re.search(
                r"SPDX(?:-License-Identifier| identifier)[^\n:]{0,5}:\s*[`*\s]*([\w.+-]+)",
                text,
                re.IGNORECASE,
            )
            if spdx:
                info["license"] = spdx[1]
            elif text.lstrip().startswith("MIT License"):
                info["license"] = "MIT"
            else:
                info["license"] = "参见 " + path
            credit = re.search(r"(?im)^Copyright[^\n]*?\d{4}\s+([^\n]{1,100})", text)
            if credit:
                owner = credit[1].strip(" .")
            break
        if notices:
            break
    files = {}
    remaining = MAX_SKILL
    todo = ["SKILL.md"]
    while todo:
        name = todo.pop(0)
        if name in files:
            continue
        if len(files) >= MAX_FILES:
            blocked.append("依赖超过 16 份文件，当前版本无法完整加载。")
            break
        if PurePosixPath(name).suffix.lower() not in (
            ".md",
            ".txt",
            ".csv",
            ".tsv",
            ".json",
            ".yaml",
            ".yml",
        ):
            blocked.append(f"尚无对应适配器的程序或二进制文件 · {name}")
            continue
        if prefix + name not in tree:
            blocked.append(f"缺少参考文件 · {name}")
            continue
        text = _blob(wid, repo, tree[prefix + name], remaining)
        remaining -= len(text.encode("utf8"))
        files[name] = text
        try:
            # Build provenance comments in several public skills mention author-only sync scripts.
            # The original comments remain visible for inspection and are included in the digest.
            links = _referenced_support_paths(prose(text))
        except ValueError:
            links = None
        if links is None:
            blocked.append("参考文件路径无法核对。")
        else:
            todo.extend(sorted(links))
    return {
        **candidate(repo, folder, info),
        "source": "github",
        "commit": commit,
        "version": commit,
        "location": location(repo, folder, ref),
        "author": owner,
        "licenseFiles": notices,
        "texts": files,
        "blocked": blocked,
    }
