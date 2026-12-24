"""CLI entry point for ``misaka doctor``."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from misaka.core.doctor import DoctorReport, run_doctor

_ICONS = {"ok": "OK", "warn": "WARN", "fail": "FAIL"}


def format_report(report: DoctorReport) -> str:
    mode = "在线探针" if report.online else "离线自检"
    lines = [
        f"Misaka 环境自检（{mode} · v{report.version} · Python {report.python} · {report.platform}）",
    ]
    for check in report.checks:
        icon = _ICONS.get(check.status, "?")
        lines.append(f"  [{icon}] {check.label}：{check.summary}")
        if check.fix:
            lines.append(f"      建议：{check.fix}")
    counts = report.to_dict()["counts"]
    lines.append(
        f"汇总：{counts['ok']} 项正常 · {counts['warn']} 项提醒 · {counts['fail']} 项异常"
    )
    return "\n".join(lines)


def run(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="misaka doctor",
        description="检查本地运行环境、模型凭据、PDF/OCR 工具链、LCM 数据库与桌面配对状态（默认纯离线）",
    )
    parser.add_argument(
        "--online",
        action="store_true",
        help="额外执行自定义网关 TCP 连通性探针（不消耗 token）",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="输出结构化 JSON 报告",
    )
    parser.add_argument(
        "--cwd",
        help="指定待检查的项目目录（默认当前目录）",
    )
    args = parser.parse_args(argv or [])
    report = run_doctor(cwd=Path(args.cwd) if args.cwd else None, online=args.online)
    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(format_report(report))
    return 0 if report.ok else 1
