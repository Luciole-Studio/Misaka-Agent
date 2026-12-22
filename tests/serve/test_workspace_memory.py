import pytest
from starlette.exceptions import HTTPException

from misaka.serve import notebook, workspaces


def test_drafts_do_not_overwrite_another_window_or_cross_a_project(tmp_path):
    one, two = [workspaces._create(tmp_path, name, None)["id"] for name in ("甲", "乙")]

    def save(wid, base, value):
        return notebook.update(
            tmp_path, wid, notebook.Change(slot="note:book", base=base, value=value)
        )

    saved = save(one, 0, "私注甲")
    assert saved["revision"] == 1
    assert save(one, 0, "私注甲") == saved
    conflict = save(one, 0, "私注乙")
    assert conflict["conflict"] and conflict["value"] == "私注甲"
    assert notebook.load(tmp_path, two) == {}
    assert save(one, 1, "")["revision"] == 2
    assert save(one, 1, "迟到写入")["conflict"]
    assert notebook.load(tmp_path, one)["note:book"]["value"] == ""


def test_project_labels_keep_paths_and_history(tmp_path):
    pid = workspaces._create(tmp_path, "甲", None)["id"]
    path = workspaces.workspace_path(tmp_path, pid)
    notebook.organize(
        tmp_path, pid, notebook.Label(name="读书会", pinned=True, archived=False)
    )
    assert workspaces.workspace_path(tmp_path, pid) == path
    assert notebook.index(tmp_path)[pid]["name"] == "读书会"
    with pytest.raises(HTTPException):
        notebook.load(tmp_path, "invalid")


def test_concurrent_authors_reopen_both_drafts_even_after_replacing_the_active_one(tmp_path):
    one, two = [workspaces._create(tmp_path, name, None)["id"] for name in ("甲", "乙")]

    def save(base, value):
        return notebook.update(tmp_path, one, notebook.Change(slot="writing:run", base=base, value=value))

    a = '{"input":{"version":2,"body":"在册户"}}'
    b = '{"input":{"version":2,"body":"全部灾户"}}'
    save(0, a)
    conflict = save(0, b)
    assert conflict["value"] == a and conflict["conflict"]
    assert len(conflict["retained"]) == 2
    assert save(0, b)["retained"] == conflict["retained"]
    assert not save(1, b)["conflict"]
    assert notebook.load(tmp_path, two) == {}
    reopened = notebook.load(tmp_path, one)
    assert {r["value"] for k, r in reopened.items() if k.startswith("saved:writing:run:")} == {a, b}
    assert len(reopened) == 3 and reopened["writing:run"]["value"] == b
    key = next(iter(conflict["retained"]))
    with pytest.raises(HTTPException):
        notebook.update(tmp_path, one, notebook.Change(slot=key, base=1, value="overwrite"))
    with pytest.raises(HTTPException):
        save(0, "apiKey=test-only")
    assert reopened == notebook.load(tmp_path, one)
