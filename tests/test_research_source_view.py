from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from misaka.core.research import source_view
from misaka.core.research.scope import MARKER, RUN_ENV, SCOPE_ENV

HTTPException = pytest.importorskip("starlette.exceptions").HTTPException
from misaka.serve import desk_store, research_store
from tests.serve.test_goal_native import _control, _native_scope, _post, _wait_until

pytest_plugins = ["tests.serve.test_goal_native"]


def test_crlf_corrections_survive_windows_study_creation(tmp_path):
    original = "[1:2]\n甲\r\n乙"
    folder = Path(research_store.study_folder(tmp_path, "ws", [], "question", excerpt=original))
    source = folder / "sources.md"
    assert source.read_bytes() == original.encode()
    with source.open(encoding="utf8") as stream:
        view = source_view._verified_pages(stream, {"name": "校订.txt"}, {2: "甲\r\n乙"})
    assert view.pages[0].text == "甲\n乙" and view.pages[0].end == 3

FIRST_TEXT = "第一行\r\n[3:33]\r\n第三行"
SECOND_TEXT = "乙书正文"


def _setup(tmp_path: Path, monkeypatch):
    base = tmp_path / "base"
    root = base / "studies" / "run1"
    root.mkdir(parents=True)
    (root / MARKER).touch()
    db_path = tmp_path / "research.db"
    with closing(sqlite3.connect(db_path)) as con, con:
        con.execute("CREATE TABLE desktop_studies (run_id TEXT, root TEXT, workspace_id TEXT, desk_digest TEXT)")
        con.execute("INSERT INTO desktop_studies VALUES (?, ?, ?, ?)", ("r1", str(base), "w1", "digest"))
        con.execute("CREATE TABLE research_runs (id TEXT, workspace TEXT, status TEXT, stop_requested INTEGER)")
        con.execute("INSERT INTO research_runs VALUES (?, ?, ?, ?)", ("r1", str(root), "active", 0))
    monkeypatch.setattr(source_view, "CFG", {"db": str(db_path)})
    monkeypatch.setenv(SCOPE_ENV, str(root))
    monkeypatch.setenv(RUN_ENV, "r1")
    monkeypatch.chdir(root)
    run = {
        "materials": [
            {"name": "dir/first.pdf", "sourceId": "a1", "printedPages": {"2": "iv"}},
            {"name": "dir/second.md", "sourceId": "b2"},
        ]
    }

    def grant(row, ws, *, dispatch):
        assert dispatch is True and row["run_id"] == "r1" and Path(ws) == root
        return run

    def permitted(b, wid, r):
        assert (b, wid, r) == (base, "w1", run)
        return None, {"1:2": FIRST_TEXT, "2:5": SECOND_TEXT}

    monkeypatch.setattr(research_store, "check_desk_grant", grant)
    monkeypatch.setattr(desk_store, "permitted", permitted)
    body = (
        "[1:2] (原书页码: iv)\n" + FIRST_TEXT + "\n\n"
        "[2:5]\n" + SECOND_TEXT + "\n\n"
        "# Selected author notes\nnever-index"
    )
    (root / "sources.md").write_text(body, encoding="utf-8", newline="")
    return base, root


def test_load_returns_verified_pages_without_notes(tmp_path, monkeypatch):
    _, root = _setup(tmp_path, monkeypatch)
    view = source_view.load(root)
    assert view is not None
    assert isinstance(view.pages, tuple) and len(view.pages) == 2
    p1, p2 = view.pages
    assert (p1.index, p1.source, p1.page, p1.label, p1.name) == (1, 1, 2, "[1:2]", "first.pdf")
    assert (p1.start, p1.end) == (2, 4)
    assert p1.text == "第一行\n[3:33]\n第三行"
    assert (p2.index, p2.source, p2.page, p2.label, p2.name) == (2, 2, 5, "[2:5]", "second.md")
    assert (p2.start, p2.end) == (7, 7)
    assert p2.text == "乙书正文"
    assert all("never-index" not in p.text for p in view.pages)


def test_load_rejects_tampered_excerpt(tmp_path, monkeypatch):
    _, root = _setup(tmp_path, monkeypatch)
    src = root / "sources.md"
    src.write_text(src.read_text(encoding="utf-8").replace("乙书正文", "篡改正文"), encoding="utf-8")
    assert source_view.load(root) is None


@pytest.mark.parametrize("bad", ["scope", "run", "cwd"])
def test_load_rejects_wrong_env_or_cwd(tmp_path, monkeypatch, bad):
    _, root = _setup(tmp_path, monkeypatch)
    other = tmp_path / "other"
    other.mkdir()
    if bad == "scope":
        monkeypatch.setenv(SCOPE_ENV, str(other))
    elif bad == "run":
        monkeypatch.setenv(RUN_ENV, "r2")
    else:
        monkeypatch.chdir(other)
    assert source_view.load(root) is None


def test_load_rejects_revoked_grant(tmp_path, monkeypatch):
    _, root = _setup(tmp_path, monkeypatch)

    def _revoke(row, ws, *, dispatch):
        raise HTTPException(403, "revoked")

    monkeypatch.setattr(research_store, "check_desk_grant", _revoke)
    assert source_view.load(root) is None


@pytest.mark.parametrize("change", ["workspace='other'", "status='paused'", "stop_requested=1"])
def test_load_rechecks_ownership_and_liveness(tmp_path, monkeypatch, change):
    _, root = _setup(tmp_path, monkeypatch)
    assert source_view.load(root) is not None
    with closing(sqlite3.connect(source_view.CFG["db"])) as db, db:
        db.execute(f"UPDATE research_runs SET {change}")
    assert source_view.load(root) is None


@pytest.mark.parametrize("file", ["sources.md", MARKER])
def test_load_rejects_hardlink(tmp_path, monkeypatch, file):
    _, root = _setup(tmp_path, monkeypatch)
    path = root / file
    try:
        os.link(path, tmp_path / "alias.md")
    except PermissionError:
        # Some Windows sandboxes forbid creating a link even in the test workspace.
        original = Path.lstat
        linked = SimpleNamespace(st_mode=path.lstat().st_mode, st_nlink=2)
        monkeypatch.setattr(Path, "lstat", lambda p: linked if p == path else original(p))
    assert source_view.load(root) is None


def test_active_native_grant_is_rechecked_after_file_changes(goal_native_env, monkeypatch):
    from misaka.core.research import bundle
    from misaka.serve import research_worker

    client, base, wid, sid, _, launched, *_ = goal_native_env
    grant = _native_scope(base, wid, sid)
    grant["materials"][0]["ranges"] = [{"first": 2, "last": 2}]
    target = _post(client, workspaceId=wid, objective="核对第二页")
    _control(client, target, "confirm", authScope=grant, budgetCap=12, closeoutReserve=2)
    run = _wait_until(lambda: launched)[0]["run"]
    root = Path(run["workspace"])
    # The service spawns from the application directory. Only the isolated worker
    # enters the authorized study. Do not pre-position the process for the tool.
    monkeypatch.chdir(base)
    monkeypatch.setenv(SCOPE_ENV, str(root))
    monkeypatch.setenv(RUN_ENV, run["id"])
    with closing(research_store.connect()) as board:
        row, _ = research_store.lookup(board, base, run["id"])
        research_worker._enter_study(row, run["workspace"])
    assert Path.cwd() == root
    archive = root / "card" / "sources.md"
    assert bundle.place(root / "sources.md", archive)
    assert (root / "sources.md").stat().st_nlink == 1
    assert archive.read_bytes() == (root / "sources.md").read_bytes()
    view = source_view.load(root)
    assert view is not None and len(view.pages) == 1
    assert view.pages[0].label == "[1:2]" and view.pages[0].text == desk_store.SAMPLE[1]
    with (root / "sources.md").open("a", encoding="utf-8") as stream:
        stream.write("\n\n# Selected author notes\nchanged")
    assert source_view.load(root) is None
