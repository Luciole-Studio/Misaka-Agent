"""Export only frozen text products of an authorized run and its source inventory."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from sqlite3 import Connection

from starlette.exceptions import HTTPException

from misaka.core.research import runs
from misaka.utils.redact import redact

NODE_KINDS = {"plan", "synthesis", "task_output", "critique", "final_critique", "divergence"}
# Keep remote links intact while stripping POSIX, drive, UNC and file: references.
_LOCATION = re.compile(
    r"""(?P<quote>[`'"])(?:file:|[a-z]:[\\/]|\\\\|/)[^\r\n`'"]*(?P=quote)|"""
    r"""https?://[^\s<>`'"\]]+|(?:(?<!\w)file:/{1,3}|[a-z]:[\\/]|\\\\|(?<![\w:/])/(?=\S))"""
    r"""(?:(?!https?://)[^\r\n<>`'"|)\[\],，。；！？])*""", re.IGNORECASE)


def public_text(value):
    def replace(match):
        text = match[0]
        return text if text.lower().startswith(("https://", "http://")) else "[本机路径]"
    return _LOCATION.sub(replace, redact(str(value or "")))


@dataclass(frozen=True)
class ExportSpec:
    con: Connection
    run: dict
    sources: list[dict]


def displayable(row):
    metadata = json.loads(row["metadata_json"] or "{}")
    return (row["kind"] in NODE_KINDS and not metadata.get("binary") and not metadata.get("saved_by_hand")
            and Path(row["path"]).suffix.lower() in {".md", ".txt", ".markdown"})


def verified_text(run, row):
    if not row or row["run_id"] != run["id"]:
        raise HTTPException(404, "找不到该研究的产物。")
    path = Path(row["path"])
    try:
        folder = Path(run["workspace"])
        if (path.resolve(strict=True) != path or not path.is_relative_to(folder)
                or path.relative_to(folder).parts[0] not in {"nodes", "final"} or not path.is_file()):
            raise ValueError("Unexpected file")
        if path.stat().st_size > 16 * 1024 * 1024:
            raise HTTPException(413, "文本成果超过 16 MiB，请在本机检查。")
        return public_text(runs.artifact_text(row))
    except (OSError, RuntimeError, ValueError):
        raise HTTPException(409, "成果文件缺失、已变动或无法核实，未导出。") from None


def report_text(con, run):
    if run["final_artifact"] and run["status"] in {"stopped", "failed", "done"}:
        row = runs.artifact(con, run["final_artifact"])
        expected = "final" if run["status"] == "done" else "partial"
        if row and row["kind"] == expected:
            return verified_text(run, row)
    if run["status"] == "done":
        raise HTTPException(409, "缺少已确认的最终报告，未导出。")
    return ""


def prepare_export(spec: ExportSpec):
    run = spec.run
    body = report_text(spec.con, run)
    if run["status"] != "done":
        if not body:
            conclusions = runs.artifacts(spec.con, run["id"], kind="synthesis")
            body = "\n\n".join(verified_text(run, item) for item in conclusions) or "尚无已保存的结论。"
        body = f"# 未完成的研究\n\n> 当前内容未经最终审定。\n\n{public_text(run['question'])}\n\n{body}"
    sources = [f"- [{i}] {public_text(s['name'])}（{s['pages']} 页）" for i, s in enumerate(spec.sources, 1)]
    return "\n".join([body.rstrip(), "", "## 选用材料清单", "",
                      *(sources or ["未选用本机材料。"]), ""])
