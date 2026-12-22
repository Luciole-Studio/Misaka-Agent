"""Explicit CLI client for a desktop-approved study. No inherited profile, tools or credentials."""

from __future__ import annotations

import argparse
import getpass
import http.client
import json
import re
import secrets
import sys
from pathlib import Path


def _post(port, path, body, token=None):
    origin = f"http://127.0.0.1:{port}"
    headers = {"Content-Type": "application/json", "Origin": origin}
    if token:
        headers["Authorization"] = "Bearer " + token
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        conn.request("POST", path, json.dumps(body).encode(), headers)
        res = conn.getresponse()
        payload = json.loads(res.read(2_000_000))
        if res.status != 200:
            raise ValueError(payload.get("error", "无法接续，请在桌面检查授权。"))
        return payload
    finally:
        conn.close()


def _parse(argv):
    p = argparse.ArgumentParser(prog="misaka research --desk", allow_abbrev=False)
    p.add_argument("--desk", required=True, action="store_true")
    p.add_argument(
        "question", nargs="?", help="研究问题，或 verify RUN_ID 核对原文记录"
    )
    p.add_argument("verify_id", nargs="?")
    controls = p.add_mutually_exclusive_group()
    controls.add_argument("--stop", metavar="RUN_ID")
    controls.add_argument("--resume", metavar="RUN_ID")
    p.add_argument("--request-id", help="重查一次操作时沿用原请求编号")
    p.add_argument("--json", action="store_true")
    p.add_argument("--native", action="store_true", help="向已连接工作台提交原生研究计划")
    p.add_argument("--deep", action="store_true", help="原生研究使用深度规划")
    p.add_argument("--auto-plan", action="store_true", help="首次授权后，范围内的研究计划自动执行")
    args = p.parse_args(argv)
    if (args.native and (not args.question or args.verify_id)) or (args.deep or args.auto_plan) and not args.native:
        p.error("请在提交研究问题时配合 --native 使用。")
    if (args.question and (args.stop or args.resume)) or bool(args.verify_id) != (
        args.question == "verify"
    ):
        p.error("请选择查看、核对、提交问题、暂停或接续中的一项。")
    return args


def run(argv):
    args = _parse(argv)
    action = (
        "stop"
        if args.stop
        else "resume"
        if args.resume
        else "verify"
        if args.verify_id
        else "plan"
        if args.question
        else "list"
    )
    request_id = args.request_id or secrets.token_hex(16)
    if action in {"stop", "resume", "plan"}:
        print("操作编号", request_id, file=sys.stderr, flush=True)
    try:
        code = (
            getpass.getpass("输入工作台中本项目的接续码：")
            if sys.stdin.isatty()
            else sys.stdin.readline()
        )
        pair = re.fullmatch(r"([1-9][0-9]{0,4})-([A-Za-z0-9_-]{40,64})", code.strip())
        if not pair or int(pair[1]) > 65535:
            raise ValueError("请使用本项目新生成的接续码。")
        port = int(pair[1])
        token = _post(port, "/api/pair", {"code": pair[2]})["token"]
        folder = Path.cwd().stat()
        body = {
            "identity": f"{folder.st_dev}:{folder.st_ino}",
            "requestId": request_id,
            "action": action,
            "runId": args.stop or args.resume or args.verify_id,
            "question": args.question if action == "plan" else None,
        }
        if args.native:
            body.update(engine="native", mode="deep" if args.deep else "standard", planApproval=not args.auto_plan)
        result = _post(port, "/api/v1/project-link/command", body, token)
    except (
        OSError,
        http.client.HTTPException,
        KeyError,
        TypeError,
        json.JSONDecodeError,
    ):
        print("未收到工作台的确定回执，请先查原操作编号，勿另发研究。", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if not args.json:
        print("工作台研究 · 请在桌面批准新计划和工具操作")
    print(json.dumps(result, ensure_ascii=False, indent=None if args.json else 2))
    return 0
