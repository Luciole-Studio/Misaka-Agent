"""Fingerprint-cached Sister profile summaries with instant structural fallback and silent background refresh."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import time
from pathlib import Path
from threading import Lock
from typing import Any

from filelock import FileLock
from filelock import Timeout as FileLockTimeout

from misaka.config import home, profiles
from misaka.config.product import current_config, setting
from misaka.utils import atomic

_LOG = logging.getLogger("misaka.network.profile_summary")
_CACHE_LOCK = Lock()
_INFLIGHT_LOCK = Lock()
_INFLIGHT: set[tuple[str, str]] = set()
_BACKGROUND_TASKS: set[asyncio.Task[Any]] = set()
_FAILED_UNTIL: dict[tuple[str, str], float] = {}
_FAILURE_COOLDOWN_SECONDS = 300

_TEMPLATE_PLACEHOLDERS = {
    "not specified yet.",
    "add concrete routing guidance here.",
}


def decode_profile_bytes(raw: bytes) -> tuple[str, str]:
    """Decode profile text cleanly: UTF-8 (with optional BOM) first, then GB18030 for Windows GBK files."""
    try:
        return raw.decode("utf-8-sig"), "utf-8"
    except UnicodeDecodeError:
        if b"\x00" in raw or raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            raise
        try:
            return raw.decode("gb18030"), "gb18030"
        except UnicodeDecodeError:
            raise UnicodeDecodeError("utf-8", raw, 0, min(1, len(raw)), "invalid UTF-8 and GB18030") from None


def _normalize_hash_bytes(data: bytes | None) -> bytes:
    if not data:
        return b""
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    return data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")


def profile_fingerprint(describe_bytes: bytes | None, soul_bytes: bytes | None = b"") -> str:
    digest = hashlib.sha256()
    digest.update(b"DESCRIBE\0")
    digest.update(_normalize_hash_bytes(describe_bytes))
    digest.update(b"\0SOUL\0")
    digest.update(_normalize_hash_bytes(soul_bytes))
    return digest.hexdigest()


def _cache_path() -> Path:
    return home.path("sister_summaries")


def _load_cache(path: Path | None = None, *, for_update: bool = False) -> dict[str, dict[str, Any]]:
    path = path if path is not None else _cache_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}
    except OSError:
        if for_update:
            raise
        return {}


def _current_fingerprint(directory: Path) -> str:
    contents = []
    for filename in ("DESCRIBE.md", "SOUL.md"):
        try:
            contents.append((directory / filename).read_bytes())
        except FileNotFoundError:
            contents.append(None)
    return profile_fingerprint(*contents)


def _save_cache_entry(key: str, entry: dict[str, Any], *, source_dir: Path | None = None, path: Path | None = None) -> bool:
    path = path if path is not None else _cache_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with _CACHE_LOCK, FileLock(f"{path}.lock", timeout=5):
            # The archive may have been edited while the provider was generating its summary.
            # A late response must not replace a newer entry saved by another writer.
            if source_dir is not None and _current_fingerprint(source_dir) != entry["hash"]:
                return False
            cache = _load_cache(path, for_update=True)
            cache[key] = entry
            atomic.write_text(str(path), json.dumps(cache, ensure_ascii=False, indent=2), mode=0o600)
            return True
    except (OSError, FileLockTimeout):
        _LOG.debug("Could not persist Sister summary cache at %s", path)
        return False


def _strip_legacy_template(sid: str, body: str) -> str:
    text = (body or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    old_intro = (
        f"# Misaka {sid} · Capability profile\n\n"
        "Last Order reads this file to decide which tasks fit this Sister. Put personality in `SOUL.md`."
    )
    if text == old_intro or text.startswith(old_intro + "\n"):
        text = text[len(old_intro) :].lstrip("\n")
        text = re.sub(r"\A## Areas of responsibility\n+(?:- Not specified yet\.\n+)?", "", text, count=1)
        text = re.sub(r"(?m)^## Good and poor task fits\n+- Add concrete routing guidance here\.$", "", text, count=1)
    return text.strip()


def _collect_lines(text: str, parts: list[str], seen: set[str], max_chars: int, *, skip: tuple[str, ...] = ()) -> None:
    total = sum(len(p) for p in parts)
    for raw in text.splitlines():
        if raw.strip() in skip:
            continue
        cleaned = re.sub(r"\s+", " ", raw.lstrip("#*-•> ").strip())
        if not cleaned or cleaned.lower() in _TEMPLATE_PLACEHOLDERS or cleaned.startswith("Last Order reads this file to decide"):
            continue
        key = cleaned.lower()
        if key in seen:
            continue
        seen.add(key)
        parts.append(cleaned)
        total += len(cleaned)
        if total >= max_chars:
            break


def _trim_at_boundary(joined: str, max_chars: int) -> str:
    if len(joined) <= max_chars:
        return joined
    window = joined[:max_chars]
    for sep in ("。", "；", ". ", "; ", "，", ", ", " "):
        cut = window.rfind(sep)
        if cut >= max_chars // 2:
            return window[: cut + (0 if sep.endswith(" ") else 1)].rstrip(" ；，") + "…"
    return window.rstrip(" ；，") + "…"


def extract_structural_summary(
    sid: str,
    description: str | None,
    describe_body: str | None,
    soul_body: str | None = None,
    *,
    max_chars: int = 320,
) -> str:
    """Build a clean, deterministic summary from headings and core points without mid-sentence hard cuts."""
    parts: list[str] = []
    seen: set[str] = set()
    _collect_lines(_strip_legacy_template(sid, describe_body or ""), parts, seen, max_chars)
    if not parts and description:
        _collect_lines(description, parts, seen, max_chars)
    if soul_body and sum(len(p) for p in parts) < max_chars // 2:
        _collect_lines(soul_body, parts, seen, max_chars,
                       skip=(f"# Misaka {sid}", f"You are Sister {sid} of the MISAKA Network."))
    return _trim_at_boundary("；".join(parts), max_chars)


def resolve_summary_model_ref() -> str | None:
    """4-level fallback: summary.model -> subagents.small_fast_model -> global default provider/model."""
    configured = str(setting("summary", "model", "", str) or "").strip()
    if configured:
        return configured
    small_fast = str(setting("subagents", "small_fast_model", "", str) or "").strip()
    if small_fast:
        return small_fast
    cfg = current_config()
    provider = str(cfg.get("provider") or "").strip()
    model = str(cfg.get("default_model") or "").strip()
    return f"{provider}/{model}" if provider and model else None


async def refresh_summary_now(
    sid: str,
    root: str,
    *,
    fingerprint: str,
    description: str | None,
    describe_body: str | None,
    soul_body: str | None,
    runtime: Any = None,
) -> str | None:
    """Generate a concise 3-4 sentence semantic summary via ModelRuntime.completeSimple and cache it."""
    source_dir = Path(root) / sid
    cache_path = _cache_path()
    cache_key = str(home.folded(source_dir))
    try:
        from misaka.ai.types import Context, SimpleStreamOptions, UserMessage
        from misaka.cli.auth_overview import create_auth_runtime

        model_ref = await asyncio.to_thread(resolve_summary_model_ref)
        if not model_ref:
            return None
        config = await asyncio.to_thread(current_config)
        rt = runtime if runtime is not None else (await create_auth_runtime(read_only=False, refresh=False)).runtime
        fallback_provider = str(config.get("provider") or "").strip() or None
        resolved = profiles.resolve_model_reference(model_ref, rt, fallback_provider=fallback_provider)
        prov, mid = resolved.split("/", 1)
        model = rt.getModel(prov, mid)
        if model is None:
            return None

        source_text = (
            f"Sister ID: {sid}\n"
            f"Frontmatter description: {description or '(none)'}\n\n"
            f"--- DESCRIBE.md ---\n{(describe_body or '')[:8000]}\n\n"
            f"--- SOUL.md ---\n{(soul_body or '')[:3000]}\n"
        )
        prompt = (
            "请为这位协作者（Sister）提炼一段 3 到 4 句的简洁分工名片（不超过 220 字，使用与原文一致的语言），"
            "只覆盖：核心研究方向、最擅长的任务、不适合或需回避的任务、以及大致工作/写作风格。"
            "不要包含模板废话、不要编造原文没有的内容，只输出纯文本摘要。\n\n"
            + source_text
        )
        ctx = Context(messages=[UserMessage(content=prompt, timestamp=int(time.time() * 1000))])
        response = await asyncio.wait_for(
            rt.completeSimple(model, ctx, SimpleStreamOptions(maxTokens=260, temperature=0.1)),
            timeout=20.0,
        )
        if getattr(response, "stopReason", None) in ("error", "aborted"):
            return None
        text = "".join(
            getattr(block, "text", "") for block in getattr(response, "content", ()) if getattr(block, "type", None) == "text"
        ).strip()
        if not text:
            return None
        saved = await asyncio.to_thread(
            _save_cache_entry,
            cache_key,
            {
                "id": sid,
                "hash": fingerprint,
                "summary": text,
                "source": "llm",
                "model": f"{model.provider}/{model.id}",
                "updated_at": int(time.time()),
            },
            source_dir=source_dir,
            path=cache_path,
        )
        return text if saved else None
    except Exception:  # noqa: BLE001 - background summary refresh must never disrupt the user
        _LOG.debug("Background summary refresh skipped for Sister %s", sid, exc_info=True)
        return None


def schedule_background_refresh(
    sid: str,
    root: str,
    *,
    fingerprint: str,
    description: str | None,
    describe_body: str | None,
    soul_body: str | None,
) -> bool:
    """Schedule a deduplicated silent background refresh if an asyncio loop is running."""
    if not ((describe_body or "").strip() or (soul_body or "").strip()):
        return False
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False

    token = (str(home.folded(Path(root) / sid)), fingerprint)
    with _INFLIGHT_LOCK:
        now = time.monotonic()
        for old_token, until in tuple(_FAILED_UNTIL.items()):
            if until <= now:
                del _FAILED_UNTIL[old_token]
        if token in _INFLIGHT or token in _FAILED_UNTIL:
            return False
        _INFLIGHT.add(token)

    async def _runner() -> None:
        summary = await refresh_summary_now(
            sid,
            root,
            fingerprint=fingerprint,
            description=description,
            describe_body=describe_body,
            soul_body=soul_body,
        )
        if summary is None:
            with _INFLIGHT_LOCK:
                _FAILED_UNTIL[token] = time.monotonic() + _FAILURE_COOLDOWN_SECONDS

    def _finished(task: asyncio.Task[Any]) -> None:
        with _INFLIGHT_LOCK:
            _INFLIGHT.discard(token)
            _BACKGROUND_TASKS.discard(task)

    coroutine = _runner()
    try:
        task = loop.create_task(coroutine)
    except Exception:  # noqa: BLE001 - a failed task factory must not strand the refresh
        coroutine.close()
        with _INFLIGHT_LOCK:
            _INFLIGHT.discard(token)
        _LOG.debug("Could not schedule Sister summary refresh", exc_info=True)
        return False
    with _INFLIGHT_LOCK:
        _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_finished)
    return True


def get_summary(
    sid: str,
    root: str | None,
    *,
    description: str | None,
    describe_body: str | None,
    soul_body: str | None = None,
    describe_bytes: bytes | None = None,
    soul_bytes: bytes | None = None,
    fingerprint: str | None = None,
    allow_background: bool = False,
) -> dict[str, Any]:
    """Return the freshest available summary immediately, scheduling silent refresh when files changed."""
    if root:
        if fingerprint is None:
            d_bytes = describe_bytes if describe_bytes is not None else (describe_body or "").encode("utf-8")
            s_bytes = soul_bytes if soul_bytes is not None else (soul_body or "").encode("utf-8")
            fingerprint = profile_fingerprint(d_bytes, s_bytes)
        cache_key = str(home.folded(os.path.join(root, sid)))
        cached = _load_cache().get(cache_key)
        if isinstance(cached, dict) and cached.get("hash") == fingerprint and isinstance(cached.get("summary"), str) and cached["summary"].strip():
            return {"summary": cached["summary"].strip(), "source": cached.get("source", "llm"), "stale": False}
    fallback = extract_structural_summary(sid, description, describe_body, soul_body)
    if allow_background and root and fingerprint is not None:
        schedule_background_refresh(
            sid,
            root,
            fingerprint=fingerprint,
            description=description,
            describe_body=describe_body,
            soul_body=soul_body,
        )
    return {"summary": fallback, "source": "structural", "stale": bool(root and (describe_body or soul_body))}
