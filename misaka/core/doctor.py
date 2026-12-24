"""Read-only environment & health diagnostics for Misaka CLI and Desktop.

Offline by default (zero network calls, zero token spend). Never emits raw API
keys, OAuth tokens, or secret credential values in any field.
"""
from __future__ import annotations

import importlib.metadata
import importlib.util
import json
import os
import platform
import shutil
import socket
import sqlite3
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

CheckStatus = Literal["ok", "warn", "fail"]
_LOCAL_KEYLESS_PROVIDERS = {"ollama", "lmstudio", "llama", "llama.cpp", "vllm", "local"}


@dataclass(slots=True)
class DoctorCheck:
    id: str
    label: str
    status: CheckStatus
    summary: str
    fix: str | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": self.id,
            "label": self.label,
            "status": self.status,
            "summary": self.summary,
        }
        if self.fix:
            payload["fix"] = self.fix
        if self.details:
            payload["details"] = self.details
        return payload


@dataclass(slots=True)
class DoctorReport:
    ok: bool
    online: bool
    platform: str
    python: str
    version: str
    checks: list[DoctorCheck]

    def to_dict(self) -> dict[str, Any]:
        counts = {
            "ok": sum(1 for c in self.checks if c.status == "ok"),
            "warn": sum(1 for c in self.checks if c.status == "warn"),
            "fail": sum(1 for c in self.checks if c.status == "fail"),
        }
        return {
            "ok": self.ok,
            "online": self.online,
            "platform": self.platform,
            "python": self.python,
            "version": self.version,
            "counts": counts,
            "checks": [c.to_dict() for c in self.checks],
        }


def _misaka_version() -> str:
    try:
        return importlib.metadata.version("misaka")
    except importlib.metadata.PackageNotFoundError:
        return "dev"


def _has_non_ascii_or_space(path: Path) -> bool:
    text = str(path)
    return any(ord(ch) > 127 for ch in text) or " " in text


def _check_runtime_paths(cwd: Path, data_home: Path) -> DoctorCheck:
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    issues: list[str] = []
    warnings: list[str] = []
    writable = False
    probe_dir = data_home
    while not probe_dir.exists() and probe_dir.parent != probe_dir:
        probe_dir = probe_dir.parent
    try:
        with tempfile.NamedTemporaryFile(dir=probe_dir, prefix=".doctor-", delete=True) as tmp:
            tmp.write(b"ok")
        writable = True
    except OSError as exc:
        issues.append(f"数据目录不可写：{exc.strerror or exc}")

    utf8_ok = sys.getfilesystemencoding().lower().replace("-", "") in {"utf8", "utf_8"}
    if not utf8_ok and os.name == "nt":
        warnings.append("文件系统编码非 UTF-8，建议开启 PYTHONUTF8=1")

    if _has_non_ascii_or_space(cwd) or _has_non_ascii_or_space(data_home):
        warnings.append("检测到中文或空格路径，请保持 UTF-8 编码配置")

    if issues:
        return DoctorCheck(
            id="runtime_paths",
            label="运行环境与目录权限",
            status="fail",
            summary="；".join(issues),
            fix="请确认 Python >= 3.12 且对 Misaka 数据目录拥有读写权限。",
            details={"python": py_ver, "writable": writable, "uvFound": bool(shutil.which("uv"))},
        )
    if warnings:
        return DoctorCheck(
            id="runtime_paths",
            label="运行环境与目录权限",
            status="warn",
            summary=f"Python {py_ver} 可用，目录可写；" + "；".join(warnings),
            details={"python": py_ver, "writable": writable, "uvFound": bool(shutil.which("uv"))},
        )
    return DoctorCheck(
        id="runtime_paths",
        label="运行环境与目录权限",
        status="ok",
        summary=f"Python {py_ver} 正常，数据目录可读写。",
        details={"python": py_ver, "writable": writable, "uvFound": bool(shutil.which("uv"))},
    )


def _probe_tcp_endpoint(url: str, timeout: float = 3.0) -> tuple[bool, str]:
    parsed = urlparse(url)
    host = parsed.hostname
    if not host:
        return False, "无效的网关地址"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True, f"{host}:{port} 可达"
    except OSError as exc:
        return False, f"{host}:{port} 连接失败（{exc.strerror or type(exc).__name__}）"


def _check_models_credentials(data_home: Path, *, online: bool) -> DoctorCheck:
    settings_path = data_home / "settings.json"
    auth_path = data_home / "auth.json"

    settings: dict[str, Any] = {}
    if settings_path.exists():
        try:
            loaded = json.loads(settings_path.read_text(encoding="utf-8-sig"))
            if isinstance(loaded, dict):
                settings = loaded
        except (OSError, ValueError):
            return DoctorCheck(
                id="models_credentials",
                label="模型与凭据配置",
                status="fail",
                summary="settings.json 格式损坏，无法解析模型配置。",
                fix="请运行 `misaka setup` 重新生成配置，或检查 settings.json 语法。",
            )

    auth_providers: set[str] = set()
    if auth_path.exists():
        try:
            auth_data = json.loads(auth_path.read_text(encoding="utf-8-sig"))
            if isinstance(auth_data, dict):
                for provider_id, entry in auth_data.items():
                    if isinstance(entry, dict) and any(
                        bool(entry.get(k)) for k in ("key", "apiKey", "access", "token")
                    ):
                        auth_providers.add(str(provider_id))
        except (OSError, ValueError):
            return DoctorCheck(
                id="models_credentials",
                label="模型与凭据配置",
                status="fail",
                summary="auth.json 凭据文件损坏，无法读取。",
                fix="请运行 `misaka setup` 重新配置模型凭据。",
            )

    env_providers = [
        name for name, val in os.environ.items()
        if val.strip() and name.endswith(("_API_KEY", "_API")) and not name.startswith("MISAKA_TEST_")
    ]
    default_provider = str(settings.get("defaultProvider") or "").strip()
    default_model = str(settings.get("defaultModel") or "").strip()

    configured_count = len(auth_providers) + len(env_providers)
    details: dict[str, Any] = {
        "defaultProvider": default_provider or None,
        "defaultModel": default_model or None,
        "authProviderCount": len(auth_providers),
        "envCredentialCount": len(env_providers),
    }

    is_keyless_local = default_provider.lower() in _LOCAL_KEYLESS_PROVIDERS
    if (not default_model and configured_count == 0) or (configured_count == 0 and not is_keyless_local):
        summary = (
            "尚未配置默认模型或可用凭据（离线本地检索仍可用）。"
            if not default_model
            else f"已选择默认模型 {default_provider}/{default_model}，但未检测到可用凭据来源。"
        )
        return DoctorCheck(
            id="models_credentials",
            label="模型与凭据配置",
            status="warn",
            summary=summary,
            fix="运行 `misaka setup` 快速配置模型与密钥，或在桌面端「设置 -> 模型设置」填写。",
            details=details,
        )

    if online:
        probe_url = None
        providers_cfg = settings.get("providers")
        if isinstance(providers_cfg, dict) and default_provider:
            entry = providers_cfg.get(default_provider)
            if isinstance(entry, dict) and isinstance(entry.get("baseUrl"), str) and entry["baseUrl"].strip():
                probe_url = entry["baseUrl"].strip()
        if probe_url:
            reachable, msg = _probe_tcp_endpoint(probe_url)
            details["onlineProbe"] = msg
            if not reachable:
                return DoctorCheck(
                    id="models_credentials",
                    label="模型与凭据配置",
                    status="warn",
                    summary=f"已配置模型 {default_provider}/{default_model}，但在线探针失败：{msg}。",
                    fix="请检查本机网络、代理设置或自定义网关地址。",
                    details=details,
                )

    model_desc = f"{default_provider}/{default_model}".strip("/") or "未指定默认模型"
    return DoctorCheck(
        id="models_credentials",
        label="模型与凭据配置",
        status="ok",
        summary=f"模型配置就绪（{model_desc}，已检测到 {configured_count} 组凭据来源）。",
        details=details,
    )


def _check_document_toolchain() -> DoctorCheck:
    has_pypdfium = importlib.util.find_spec("pypdfium2") is not None
    has_pypdf = importlib.util.find_spec("pypdf") is not None or importlib.util.find_spec("PyPDF2") is not None
    has_pdftotext = bool(shutil.which("pdftotext"))
    has_pdftoppm = bool(shutil.which("pdftoppm"))
    has_tesseract = bool(shutil.which("tesseract"))

    details = {
        "pypdfium2": has_pypdfium,
        "pypdf": has_pypdf,
        "pdftotext": has_pdftotext,
        "pdftoppm": has_pdftoppm,
        "tesseract": has_tesseract,
    }
    if not (has_pypdfium or has_pypdf or has_pdftotext):
        return DoctorCheck(
            id="document_toolchain",
            label="PDF 与 OCR 工具链",
            status="fail",
            summary="未检测到可用 PDF 解析库（pypdfium2 / pypdf / pdftotext）。",
            fix="请重新同步依赖 `uv sync --locked` 或安装 Poppler 工具链。",
            details=details,
        )
    missing_optional = []
    if not has_pdftotext:
        missing_optional.append("pdftotext")
    if not has_tesseract:
        missing_optional.append("tesseract")
    if missing_optional:
        return DoctorCheck(
            id="document_toolchain",
            label="PDF 与 OCR 工具链",
            status="warn",
            summary=f"内置 PDF 解析可用；缺少可选外部工具：{', '.join(missing_optional)}（扫描件 OCR 受限）。",
            fix="如需处理扫描版 PDF，请安装 Poppler 与 Tesseract，或使用桌面端自带工具包。",
            details=details,
        )
    return DoctorCheck(
        id="document_toolchain",
        label="PDF 与 OCR 工具链",
        status="ok",
        summary="PDF 解析与 OCR 工具链完整可用。",
        details=details,
    )


def _sqlite_quick_check(db_path: Path) -> tuple[bool, str]:
    try:
        uri = f"{db_path.resolve().as_uri()}?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=2.0)
        try:
            row = con.execute("PRAGMA quick_check").fetchone()
            ok = bool(row and str(row[0]).lower() == "ok")
            return ok, "ok" if ok else str(row[0] if row else "unknown")
        finally:
            con.close()
    except sqlite3.Error as exc:
        return False, str(exc)


def _check_storage_db(cwd: Path, data_home: Path) -> DoctorCheck:
    candidates: list[tuple[str, Path]] = []
    project_meta = cwd / ".misaka"
    if project_meta.is_dir():
        for db_file in sorted(project_meta.glob("*.db")):
            candidates.append((db_file.name, db_file))
    desktop_db = data_home / "desktop" / "workspaces.db"
    if desktop_db.exists():
        candidates.append(("workspaces.db", desktop_db))
    checked: dict[str, str] = {}
    broken: list[str] = []
    for name, path in candidates:
        if not path.exists():
            continue
        ok, status = _sqlite_quick_check(path)
        checked[name] = status
        if not ok:
            broken.append(f"{name}: {status}")
    if broken:
        return DoctorCheck(
            id="storage_db",
            label="本地存储与 SQLite 数据库",
            status="fail",
            summary="检测到 SQLite 数据库完整性异常：" + "；".join(broken),
            fix="请先备份受损数据库文件，再通过桌面端「恢复备份」或新建干净工作区恢复。",
            details={"databases": checked},
        )
    if not checked:
        return DoctorCheck(
            id="storage_db",
            label="本地存储与 SQLite 数据库",
            status="ok",
            summary="尚未初始化项目数据库（首次使用时自动创建）。",
            details={"databases": {}},
        )
    return DoctorCheck(
        id="storage_db",
        label="本地存储与 SQLite 数据库",
        status="ok",
        summary=f"已校验 {len(checked)} 个本地 SQLite 数据库（{', '.join(checked)}），完整性正常。",
        details={"databases": checked},
    )


def _check_panel_desktop(data_home: Path) -> DoctorCheck:
    desktop_dir = data_home / "desktop"
    link_file = data_home / "project-links.json"
    daemon_pid = data_home / "net-daemon.pid"
    details: dict[str, Any] = {
        "desktopDirExists": desktop_dir.exists(),
        "projectLinksPresent": link_file.exists(),
        "daemonPidPresent": daemon_pid.exists(),
    }
    if link_file.exists():
        try:
            parsed = json.loads(link_file.read_text(encoding="utf-8-sig"))
            if isinstance(parsed, dict):
                details["linkedProjects"] = len(parsed)
        except (OSError, ValueError):
            return DoctorCheck(
                id="panel_desktop",
                label="面板守护进程与桌面配对",
                status="warn",
                summary="桌面配对文件 project-links.json 无法解析。",
                fix="请在桌面端「项目连接」重新生成配对码，并在 CLI 运行 `/goal connect`。",
                details=details,
            )
    return DoctorCheck(
        id="panel_desktop",
        label="面板守护进程与桌面配对",
        status="ok",
        summary="本地面板与桌面配对状态正常。",
        details=details,
    )


def run_doctor(*, cwd: Path | None = None, data_home: Path | None = None, online: bool = False) -> DoctorReport:
    """Run deterministic environment diagnostics.

    Offline by default (``online=False``): performs zero network I/O and spends
    zero model tokens. Never exposes credential secrets in the returned report.
    """
    from misaka.config import home as misaka_home

    work_dir = (cwd or Path.cwd()).resolve()
    home_dir = (data_home or misaka_home.home()).resolve()

    checks = [
        _check_runtime_paths(work_dir, home_dir),
        _check_models_credentials(home_dir, online=online),
        _check_document_toolchain(),
        _check_storage_db(work_dir, home_dir),
        _check_panel_desktop(home_dir),
    ]
    return DoctorReport(
        ok=all(c.status != "fail" for c in checks),
        online=online,
        platform=f"{platform.system()} {platform.machine()}",
        python=f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        version=_misaka_version(),
        checks=checks,
    )
