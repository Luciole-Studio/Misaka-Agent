from __future__ import annotations

import json
import os
import socket
import sqlite3
from pathlib import Path

from starlette.testclient import TestClient

from misaka.cli import doctor as doctor_cli
from misaka.core.doctor import run_doctor
from misaka.serve.app import ServeConfig, create_app


def test_doctor_offline_makes_zero_network_calls_and_redacts_secrets(tmp_path: Path, monkeypatch) -> None:
    def _no_network(*_args, **_kwargs):
        raise AssertionError("offline doctor must not open sockets")

    monkeypatch.setattr(socket, "create_connection", _no_network)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-super-secret-value-123456")

    data_home = tmp_path / "home"
    data_home.mkdir()
    (data_home / "settings.json").write_text(
        json.dumps({"defaultProvider": "openai", "defaultModel": "gpt-5.4"}),
        encoding="utf-8",
    )
    (data_home / "auth.json").write_text(
        json.dumps({"openai": {"key": "sk-file-secret-abcdef"}}),
        encoding="utf-8",
    )

    report = run_doctor(cwd=tmp_path, data_home=data_home, online=False)
    payload = report.to_dict()
    serialized = json.dumps(payload, ensure_ascii=False)
    assert payload["online"] is False
    assert "sk-super-secret-value-123456" not in serialized
    assert "sk-file-secret-abcdef" not in serialized
    assert {c["id"] for c in payload["checks"]} == {
        "runtime_paths",
        "models_credentials",
        "document_toolchain",
        "storage_lcm",
        "panel_desktop",
    }


def test_doctor_detects_corrupt_sqlite_db(tmp_path: Path) -> None:
    data_home = tmp_path / "home"
    data_home.mkdir()
    misaka_dir = tmp_path / ".misaka"
    misaka_dir.mkdir()
    (misaka_dir / "lcm.db").write_bytes(b"not a valid sqlite database file at all")

    report = run_doctor(cwd=tmp_path, data_home=data_home, online=False)
    storage = next(c for c in report.checks if c.id == "storage_lcm")
    assert storage.status == "fail"
    assert report.ok is False


def test_doctor_valid_sqlite_db_passes_including_hash_path(tmp_path: Path) -> None:
    project = tmp_path / "proj#1"
    data_home = tmp_path / "home"
    data_home.mkdir()
    misaka_dir = project / ".misaka"
    misaka_dir.mkdir(parents=True)
    db_path = misaka_dir / "goals.db"
    con = sqlite3.connect(db_path)
    con.execute("CREATE TABLE t (id INTEGER PRIMARY KEY)")
    con.commit()
    con.close()

    report = run_doctor(cwd=project, data_home=data_home, online=False)
    storage = next(c for c in report.checks if c.id == "storage_lcm")
    assert storage.status == "ok"


def test_doctor_warns_when_default_model_has_zero_credentials(tmp_path: Path, monkeypatch) -> None:
    for key in list(os.environ):
        if key.endswith(("_API_KEY", "_API")):
            monkeypatch.delenv(key, raising=False)
    data_home = tmp_path / "home"
    data_home.mkdir()
    (data_home / "settings.json").write_text(
        json.dumps({"defaultProvider": "openai", "defaultModel": "gpt-5.4"}),
        encoding="utf-8",
    )
    report = run_doctor(cwd=tmp_path, data_home=data_home, online=False)
    model_check = next(c for c in report.checks if c.id == "models_credentials")
    assert model_check.status == "warn"


def test_doctor_cli_json_and_text_output(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path / "home"))
    rc = doctor_cli.run(["--json", "--cwd", str(tmp_path)])
    out = capsys.readouterr().out
    parsed = json.loads(out)
    assert rc in (0, 1)
    assert "checks" in parsed and "counts" in parsed

    doctor_cli.run(["--cwd", str(tmp_path)])
    text_out = capsys.readouterr().out
    assert "Misaka 环境自检" in text_out


def test_serve_doctor_endpoint_is_readonly_and_offline(tmp_path: Path, monkeypatch) -> None:
    def _no_network(*_args, **_kwargs):
        raise AssertionError("desktop doctor endpoint must remain strictly offline")

    monkeypatch.setattr(socket, "create_connection", _no_network)
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path / "home"))
    app = create_app(ServeConfig(port=8765, root=tmp_path / "desktop"))
    with TestClient(app, base_url=app.state.origin, headers={"Origin": app.state.origin}) as client:
        token = client.post("/api/pair", json={"code": app.state.auth.issue_code()}).json()["token"]
        client.headers.update({"Authorization": f"Bearer {token}"})
        resp = client.get("/api/v1/diagnostics/doctor")
        assert resp.status_code == 200
        data = resp.json()
        assert data["online"] is False
        assert len(data["checks"]) == 5
