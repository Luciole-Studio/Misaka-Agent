from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from starlette.exceptions import HTTPException

from misaka.core.platform import tasks
from misaka.core.research import recovery as native_recovery
from misaka.core.research import runs
from misaka.serve.exports import ExportSpec, prepare_export
from misaka.serve.recovery import RunCommand, control_run


@pytest.fixture
def research(tmp_path):
    with closing(tasks.connect(str(tmp_path / "board.sqlite"))) as con:
        run = runs.create(con, workspace=tmp_path, question="如何核对？")
        yield con, run


async def test_stop_ack_is_not_terminal(research):
    con, run = research
    launch = AsyncMock()
    receipt = await control_run(RunCommand(con, run, "stop", "request", launch, running=True))
    assert receipt["status"] == "accepted"
    assert runs.get(con, run["id"])["status"] == "stopping"
    launch.assert_not_awaited()


async def test_resume_checks_live_owner(research, monkeypatch):
    con, run = research
    runs.set_state(con, run["id"], status="stopped")
    launch = AsyncMock()
    monkeypatch.setattr(native_recovery, "verify_takeover", AsyncMock(return_value=SimpleNamespace(ok=False)))
    with pytest.raises(HTTPException) as exc:
        await control_run(RunCommand(con, runs.get(con, run["id"]), "resume", "request", launch))
    assert exc.value.status_code == 409
    assert runs.get(con, run["id"])["status"] == "stopped"
    launch.assert_not_awaited()


def test_export_redacts_local_paths(research):
    con, run = research
    body = ("# 未完成的结论\n据原文 [1:2]。\n"
            f"备忘 `{run['workspace']}/test file.md`\n"
            "`/tmp/temporary folder/private document.pdf`\n"
            r"C:\Users\Alice\secret.pdf" "\n/file/on/another/disk\n"
            "file:///tmp/private/record.txt\nhttps://example.org/entry?a=1\n")
    aid, _ = runs.write_text(con, run["id"], "partial", "partial", "final/incomplete.md", body)
    runs.set_state(con, run["id"], status="stopped", final_artifact=aid)
    export = prepare_export(ExportSpec(con, runs.get(con, run["id"]), [{"name": "甲县志.pdf", "pages": 6}]))
    assert "[1:2]" in export and "甲县志.pdf" in export and "未完成" in export
    assert "https://example.org/entry?a=1" in export
    for item in ("Alice", "private document.pdf", "file.md", "/file/", run["workspace"], "file://", "/tmp/private/"):
        assert item not in export


def test_export_rejects_changed_artifact(research):
    con, run = research
    aid, path = runs.write_text(con, run["id"], "final", "final", "final/report.md", "final")
    runs.set_state(con, run["id"], status="done", final_artifact=aid)
    from pathlib import Path
    Path(path).write_text("altered")
    with pytest.raises(HTTPException):
        prepare_export(ExportSpec(con, runs.get(con, run["id"]), []))


def test_unquoted_paths_with_spaces_are_not_partially_exposed():
    from misaka.serve.exports import public_text

    text = (r"检查 C:\Users\示例 姓名\研究 原件\稿件.pdf" "\n"
            "或 /home/Fake User/private/report.md [1:2] https://example.org/entry\n"
            "观点甲 / 观点乙")
    assert public_text("profile: public") == "profile: public"
    safe = public_text(text)
    assert all(token not in safe for token in ("示例", "姓名", "研究", "稿件", "Fake", "User", "private", "report"))
    assert "[1:2]" in safe and "https://example.org/entry" in safe and "观点甲 / 观点乙" in safe


async def test_revoked_run_resume_is_refused_before_launch(research):
    con, run = research
    runs.set_state(con, run["id"], phase="withdrawn", status="revoked")
    launch = AsyncMock()
    with pytest.raises(HTTPException) as exc:
        await control_run(RunCommand(con, runs.get(con, run["id"]), "resume", "request", launch))
    assert exc.value.status_code == 409
    assert not launch.await_count
    assert runs.get(con, run["id"])["status"] == "revoked"
