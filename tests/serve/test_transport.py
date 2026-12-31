"""Local-only HTTP service. Never read a user's profile or use real model keys."""

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from starlette.testclient import TestClient

from misaka.serve.app import ServeConfig, create_app
from misaka.serve.auth import Pairing
from misaka.serve.contracts import Change, Hello, Snapshot
from misaka.serve.events import EventBus


@pytest.fixture
def client(tmp_path):
    app = create_app(ServeConfig(port=8765, root=tmp_path))
    with TestClient(
        app, base_url=app.state.origin, headers={"Origin": app.state.origin}
    ) as c:
        yield c


def pair(client, code):
    response = client.post("/api/pair", json={"code": code})
    assert response.status_code == 200
    token = response.json()["token"]
    return {"Authorization": f"Bearer {token}"}


def test_pair_once(client):
    code = client.app.state.auth.issue_code()
    auth = pair(client, code)
    assert client.post("/api/pair", json={"code": code}).status_code == 401
    assert client.get("/api/hello").status_code == 401
    hello = client.get("/api/hello", headers=auth).json()
    assert hello["apiMajors"] == [1]
    assert {"events", "setup", "workspaces", "reading", "sessions", "research"} <= set(
        hello["capabilities"]
    )
    assert client.post("/api/v1/pair-code").status_code == 401
    second = client.post("/api/v1/pair-code", headers=auth).json()["code"]
    assert pair(client, second) != auth


def test_no_foreign_origin(client):
    code = client.app.state.auth.issue_code()
    for origin in ["https://other.test", "null", "http://127.0.0.1:8000"]:
        assert (
            client.post(
                "/api/pair", json={"code": code}, headers={"Origin": origin}
            ).status_code
            == 403
        )
    auth = pair(client, code)
    assert (
        client.get("/api/hello", headers={**auth, "Host": "evil.test"}).status_code
        == 403
    )
    assert (
        client.get("/api/hello", headers={**auth, "Origin": "null"}).status_code == 403
    )
    del client.headers["Origin"]
    assert client.post("/api/v1/pair-code", headers=auth).status_code == 403
    assert client.get("/api/hello", headers=auth).status_code == 200


def test_stream_requires_session(client):
    assert client.get("/api/v1/events?workspaceId=demo").status_code == 401
    auth = pair(client, client.app.state.auth.issue_code())
    assert (
        client.get("/api/v1/events?token=" + auth["Authorization"][7:]).status_code
        == 401
    )
    assert client.get("/api/v1/events", headers=auth).status_code == 400
    assert client.head("/api/v1/events", headers=auth).status_code == 405


def _child_env(home):
    env = {
        key: os.environ[key]
        for key in ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP")
        if key in os.environ
    }
    env.update(MISAKA_HOME=str(home), MISAKA_OFFLINE="1", PYTHONUTF8="1")
    return env


def test_serve_cli_is_lazy(tmp_path):
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys
from misaka.cli.app import _parser
args = _parser().parse_args(['serve', '--desktop'])
assert (args.host, args.port, args.desktop) == ('127.0.0.1', 0, True)
assert 'misaka.serve.app' not in sys.modules
assert 'uvicorn' not in sys.modules and 'starlette' not in sys.modules
sys.modules['uvicorn'] = None
from misaka.cli.app import main
assert main(['serve']) == 2
""",
        ],
        env=_child_env(tmp_path),
        check=False,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    assert "misaka[serve]" in result.stderr


def test_serve_rejects_foreign_binding():
    from misaka.cli.app import _parser

    with pytest.raises(SystemExit):
        _parser().parse_args(["serve", "--host", "0.0.0.0"])
    with pytest.raises(ValueError):
        create_app(ServeConfig(host="localhost", port=8765))


def test_desktop_control_is_private(client):
    manager = {"Authorization": "Bearer " + client.app.state.auth.issue_manager()}
    first = client.app.state.auth.issue_code(desktop=True)
    window = pair(client, first)
    assert (
        client.post(
            "/api/v1/pair-code", json={"desktop": True}, headers=window
        ).status_code
        == 403
    )
    ticket = client.post("/api/v1/pair-code", json={"desktop": True}, headers=manager)
    new_window = pair(client, ticket.json()["code"])
    auth = client.app.state.auth
    assert (
        auth.authenticate(new_window["Authorization"]).client_id
        == auth.authenticate(window["Authorization"]).client_id
    )
    assert client.get("/api/v1/activity", headers=window).status_code == 403
    activity = client.get("/api/v1/activity", headers=manager).json()
    assert activity["active"] == 0
    endpoint = "/api/v1/stop-all"
    assert (
        client.post(endpoint, json={"confirm": True}, headers=manager).status_code
        == 409
    )
    confirm = {"confirm": True, "serverInstanceId": activity["serverInstanceId"]}
    stale = {**confirm, "serverInstanceId": "old-instance"}
    assert client.post(endpoint, json=stale, headers=manager).status_code == 409
    assert client.post(endpoint, json=confirm, headers=window).status_code == 403
    assert client.post(endpoint, json=confirm, headers=manager).json() == activity


def test_live_desktop_service(tmp_path):
    """Exercise the actual CLI, readiness pipe, socket, same-origin UI and SSE."""

    ui = tmp_path / "中文 页面"
    ui.mkdir()
    (ui / "index.html").write_text("<title>Misaka</title>", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-m", "misaka", "serve", "--desktop", "--ui-dir", str(ui)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=_child_env(tmp_path / "home"),
    )
    with proc, ThreadPoolExecutor(max_workers=1) as pool:
        try:
            line = pool.submit(proc.stdout.readline).result(timeout=25)
            assert line and proc.poll() is None, (
                proc.stderr.read() if not line else "exited early"
            )
            ready = json.loads(line)
            origin = ready["origin"]
            assert origin.startswith("http://127.0.0.1:")
            with httpx.Client(
                base_url=origin, headers={"Origin": origin}, trust_env=False
            ) as client:
                assert client.get("/").text == "<title>Misaka</title>"
                manager = {"Authorization": "Bearer " + ready["managerToken"]}
                hello = client.get("/api/hello", headers=manager).json()
                assert (
                    Hello.model_validate(hello).serverInstanceId
                    == ready["serverInstanceId"]
                )
                assert client.get("/api/hello").status_code == 401
                client.headers.update(pair(client, ready["pairCode"]))
                created = client.post("/api/v1/workspaces", json={"name": "县志核查"})
                assert created.status_code == 200, created.text
                wid = created.json()["id"]
                with client.stream(
                    "GET", "/api/v1/events", params={"workspaceId": wid}
                ) as stream:
                    assert stream.headers["content-type"].startswith(
                        "text/event-stream"
                    )
                    lines = stream.iter_lines()
                    assert next(lines).startswith("id: ")
                    change = json.loads(next(lines).removeprefix("data: "))
                    assert change["workspaceId"] == wid
                    assert change["kind"] == "resync"
                    assert change["serverInstanceId"] == hello["serverInstanceId"]
                    assert next(lines) == ""
                    # Make a write from a second client, while the first stays subscribed.
                    browser_code = client.post("/api/v1/pair-code", json={}).json()[
                        "code"
                    ]
                    browser = pair(client, browser_code)
                    session = client.post(
                        "/api/v1/sessions",
                        headers=browser,
                        json={"workspaceId": wid, "title": "初读"},
                    )
                    assert session.status_code == 200, session.text
                    assert next(lines).startswith("id: ")
                    event = json.loads(next(lines).removeprefix("data: "))
                    assert event["kind"] == "session"
                    assert (
                        Change.model_validate(event).objectId
                        == Snapshot.model_validate(session.json()).id
                    )
                    assert event["sequence"] == change["sequence"] + 1
                    assert event["workspaceId"] == wid
                    assert "初读" not in str(event)
                assert client.get("/api/v1/unknown").status_code == 404
            proc.stdin.close()
            assert proc.wait(timeout=15) == 0
            logs = proc.stderr.read() + proc.stdout.read()
            for secret in (
                ready["pairCode"],
                ready["managerToken"],
                client.headers["Authorization"][7:],
            ):
                assert secret.encode() not in logs
        finally:
            if proc.poll() is None:
                proc.kill()


def test_expiring_tickets_and_throttled_browser_guesses(client):
    now = 1000
    auth = client.app.state.auth = Pairing(clock=lambda: now)
    code = auth.issue_code()
    assert len(code) == 8 and code.isascii() and code.isdigit()
    now += auth.CODE_TTL
    assert client.post("/api/pair", json={"code": code}).status_code == 401
    valid = auth.issue_code()
    for _ in range(auth.MAX_FAILURES - 1):
        assert client.post("/api/pair", json={"code": "invalid"}).status_code == 401
    assert client.post("/api/pair", json={"code": valid}).status_code == 429
    pair(client, auth.issue_code(desktop=True))
    now += 60
    session = pair(client, valid)
    now += auth.SESSION_TTL
    assert client.get("/api/hello", headers=session).status_code == 401


def test_tickets_and_tokens_do_not_cross_instances(client):
    auth = client.app.state.auth
    session = pair(client, auth.issue_code())
    ticket = auth.issue_code(desktop=True)
    client.app.state.auth = Pairing()
    assert client.post("/api/pair", json={"code": ticket}).status_code == 401
    assert client.get("/api/hello", headers=session).status_code == 401


@pytest.mark.parametrize("method", ["DELETE", "PUT", "PATCH"])
def test_json_write_limit(client, method):
    from starlette.responses import JSONResponse

    async def read_body(request):
        return JSONResponse({"size": len(await request.body())})

    client.app.add_route("/api/v1/test-limit", read_body, methods=[method])
    session = pair(client, client.app.state.auth.issue_code())
    body = (b"x" * 524288 for _ in range(3))
    assert client.request(method, "/api/v1/test-limit", headers=session, content=body).status_code == 413


def test_reject_oversized_or_malformed_pair_body(client):
    assert client.post("/api/pair", json={"code": "x" * 8192}).status_code == 413
    chunks = (b"x" * 512 for _ in range(16))
    assert client.post("/api/pair", content=chunks).status_code == 413
    for body in [b"{", b"true", b"[]", b'{"code":[]}', b"\xff"]:
        assert client.post("/api/pair", content=body).status_code == 400


def test_default_root_obeys_home_governance():
    from misaka.config import home

    app = create_app(ServeConfig(port=9786))
    assert app.state.root == home.path("desktop")
    assert app.state.root.is_dir()


def test_absolute_desktop_paths_need_no_os_home(monkeypatch, tmp_path):
    from misaka.utils import paths

    monkeypatch.setattr(paths, "homedir", lambda: pytest.fail("isolated service has no OS user profile"))
    assert paths.resolvePath(str(tmp_path)) == str(tmp_path)
    assert paths.normalizePath("~", {"homeDir": str(tmp_path)}) == str(tmp_path)
    assert paths.normalizePath("~/input", {"expandTilde": False}) == "~/input"


def test_refuse_redirected_default_root(tmp_path):
    from misaka.config import home

    state = home.path("desktop").parent
    state.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError):
        create_app(ServeConfig(port=9786))
    assert list(tmp_path.iterdir()) == []


def test_only_explicit_ui_assets_are_available(tmp_path):
    ui = tmp_path / "ui"
    assets = ui / "assets"
    assets.mkdir(parents=True)
    (ui / "index.html").write_bytes(b"Misaka")
    (assets / "app.js").write_bytes(b"const id = 1")
    (ui / ".env").write_bytes(b"secret")
    (ui / "private.txt").write_bytes(b"private")
    external = tmp_path / "private.js"
    external.write_bytes(b"secret")
    (assets / "outside.js").symlink_to(external)
    app = create_app(ServeConfig(port=8765, ui_dir=ui))
    with TestClient(app, base_url=app.state.origin) as client:
        assert client.get("/project/demo").content == b"Misaka"
        response = client.get("/assets/app.js")
        assert response.content == b"const id = 1"
        assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
        assert response.headers["x-content-type-options"] == "nosniff"
        assert "access-control-allow-origin" not in response.headers
        assert client.get("/", headers={"host": "localhost:8765"}).status_code == 403
        assert client.get("/api/hello").status_code == 401
        for url in [
            "/.env",
            "/private.txt",
            "/assets/outside.js",
            "/%2e%2e/private.js",
            "/app.js.map",
        ]:
            assert client.get(url).status_code == 404


async def test_workspace_stream_resync_and_cleanup():
    events = EventBus("instance")
    stream = events.stream("active", lambda: True)
    first = await anext(stream)
    assert json.loads(first.split("data: ")[1])["kind"] == "resync"
    events.emit("other", "session", "unrelated")
    events.emit("active", "session", "correct")
    changed = await anext(stream)
    data = json.loads(changed.split("data: ")[1])
    assert data["objectId"] == "correct" and data["sequence"] == 1
    for _ in range(33):
        events.emit("active", "session", "newer")
    resync = json.loads((await anext(stream)).split("data: ")[1])
    assert resync["kind"] == "resync" and resync["sequence"] == 34
    events.close()
    with pytest.raises(StopAsyncIteration):
        await anext(stream)
    assert not events.listeners


def test_unknown_workspace_cannot_subscribe(client):
    auth = pair(client, client.app.state.auth.issue_code())
    assert (
        client.get("/api/v1/events?workspaceId=missing", headers=auth).status_code
        == 404
    )


def test_desktop_refuses_redirected_credential_file(tmp_path):
    output = tmp_path / "handshake.log"
    with output.open("wb") as stdout:
        proc = subprocess.run(
            [sys.executable, "-m", "misaka", "serve", "--desktop"],
            stdin=subprocess.PIPE,
            stdout=stdout,
            stderr=subprocess.PIPE,
            env=_child_env(tmp_path / "home"),
            timeout=15,
            check=False,
        )
    assert proc.returncode == 2 and output.stat().st_size == 0


def test_sensitive_failures_are_redacted(client, caplog):
    from starlette.routing import Route

    async def broken(request):
        raise RuntimeError("private-body-123")

    client.app.router.routes.append(Route("/api/v1/broken", broken))
    auth = pair(client, client.app.state.auth.issue_code())
    response = client.get("/api/v1/broken", headers=auth)
    assert response.status_code == 500 and response.json()["error"]
    assert "private-body-123" not in response.text + caplog.text


def test_desktop_tickets_remain_available_when_browser_pending(client):
    auth = client.app.state.auth
    for _ in range(16):
        auth.issue_code()
    manager = {"Authorization": "Bearer " + auth.issue_manager()}
    ticket = client.post("/api/v1/pair-code", json={"desktop": True}, headers=manager)
    assert ticket.status_code == 200
    pair(client, ticket.json()["code"])


def test_static_mime_independent_of_local_registry(tmp_path, monkeypatch):
    # Some Windows file associations classify .js as plain text. Browser module
    # loading must still work with X-Content-Type-Options set to nosniff.
    import starlette.responses

    monkeypatch.setattr(
        starlette.responses, "guess_type", lambda _: ("text/plain", None)
    )
    ui = tmp_path / "dist"
    ui.mkdir()
    for filename in ("index.html", "app.js", "app.css"):
        (ui / filename).write_bytes(b"")
    app = create_app(ServeConfig(port=8765, ui_dir=ui))
    with TestClient(app, base_url=app.state.origin) as c:
        assert c.get("/").headers["content-type"].startswith("text/html")
        assert c.get("/app.js").headers["content-type"].startswith("text/javascript")
        assert c.get("/app.css").headers["content-type"].startswith("text/css")


@pytest.mark.skipif(os.name == "nt", reason="POSIX profile permissions")
def test_fresh_profile_is_private(tmp_path, monkeypatch):
    from misaka.config import home

    fresh = tmp_path / "first launch"
    monkeypatch.setenv(home.ENV_HOME, str(fresh))
    create_app(ServeConfig(port=8765))
    assert fresh.stat().st_mode & 0o077 == 0
