"""Launch the paired browser client against its own local research profile."""
import argparse
import json
import os
import re
import subprocess
import webbrowser
from http.client import HTTPConnection
from pathlib import Path
from uuid import uuid4


def check(port, code):
    def request(path, data=None, token=None):
        headers = {"Origin": f"http://127.0.0.1:{port}"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if data is not None:
            headers["Content-Type"] = "application/json"
        client = HTTPConnection("127.0.0.1", port, timeout=20)
        try:
            client.request("GET" if data is None else "POST", path,
                           None if data is None else json.dumps(data), headers)
            response = client.getresponse()
            if response.status != 200:
                raise SystemExit(f"HTTP {response.status} on {path}")
            return response.read()
        finally:
            client.close()
    if b"<script" not in request("/"):
        raise SystemExit("Missing browser bundle")
    token = json.loads(request("/api/pair", {"code": code}))["token"]
    hello = json.loads(request("/api/hello", token=token))
    if 1 not in hello["apiMajors"]:
        raise SystemExit("Expected API v1")
    initial = json.loads(request("/api/v1/workspaces", token=token))
    if initial["workspaces"]:
        raise SystemExit("Unexpected test workspace")
    print("Browser build, pairing, API and isolated workspace verified.", hello["agentVersion"])


def run(root, home, *, probe=False, launch=True):
    python = root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    ui = root / "gui/apps/web/dist"
    if not python.is_file() or not (ui / "index.html").is_file():
        raise SystemExit("请先按 README 构建界面，并安装 Agent 的 serve 依赖。")
    env = os.environ.copy()
    if os.pathsep in str(root):
        raise SystemExit("仓库路径包含 Python 搜索路径分隔符。")
    env.update(MISAKA_HOME=str(home), PYTHONUTF8="1", MISAKA_OFFLINE="1", MISAKA_TELEMETRY="0",
               PYTHONPATH=str(root))
    if probe:
        for name in list(env):
            if name.upper().endswith(("_TOKEN", "_KEY", "_SECRET", "_API", "_PROXY")):
                env.pop(name)
    # Browser pairing has no native directory picker or desktop-manager privileges.
    child = subprocess.Popen([str(python), "-B", "-m", "misaka", "serve", "--ui-dir", str(ui)],
                             cwd=root, env=env, stdout=subprocess.PIPE,
                             text=True, encoding="utf8", stdin=subprocess.DEVNULL)
    try:
        origin = child.stdout.readline().strip()
        ticket = child.stdout.readline().strip()
        match = re.fullmatch(r"Open (http://127\.0\.0\.1:(\d{1,5}))", origin)
        if not match or not ticket.startswith("Pairing code (valid for 2 minutes): "):
            raise SystemExit("服务未正常启动，请查看上面的提示。")
        code = ticket.rsplit(": ", 1)[-1]
        if probe:
            return check(int(match[2]), code)
        print(f"研究工作台  {match[1]}\n配对码  {code}  （两分钟内有效）\n"
              f"研究数据  {home}\n请保留本窗口。保存稿件后按 Ctrl+C 停止服务。", flush=True)
        if launch:
            for name in list(os.environ):
                if name.upper().endswith(("_TOKEN", "_KEY", "_SECRET", "_API")):
                    os.environ.pop(name)
            webbrowser.open(match[1])
        for line in child.stdout:
            print(line, end="")
        raise SystemExit(child.wait())
    except KeyboardInterrupt:
        pass
    finally:
        child.stdout.close()
        if child.poll() is None:
            try:
                child.wait(timeout=0.1 if probe else 6)
            except subprocess.TimeoutExpired:
                child.terminate()
                child.wait(timeout=10)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="打开 Misaka 共读与研究工作台")
    parser.add_argument("--workspace", type=Path, default=Path.cwd(), help="Misaka 仓库根目录")
    parser.add_argument("--no-browser", action="store_true", help="手动打开地址")
    parser.add_argument("--check", action="store_true", help="在临时目录测试服务与配对后退出")
    opts = parser.parse_args()
    workspace = opts.workspace.resolve()
    if opts.check:
        where = workspace / ".work" / "web-check" / uuid4().hex
        run(workspace, where / "home", probe=True, launch=False)
    else:
        data = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Misaka-Research-Pilot"
        run(workspace, data, launch=not opts.no_browser)
