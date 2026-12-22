"""A hidden service must not spawn visible console windows for extraction and cards."""

import subprocess
from types import SimpleNamespace

import pytest

from misaka.core.documents import index
from misaka.core.research.node import ProcessSpawner


@pytest.mark.parametrize("mode,flag", [("1", 0x08000000), ("0", 0)])
def test_desktop_worker_and_pdf_inherit_hidden_windows(monkeypatch, mode, flag):
    monkeypatch.setenv("MISAKA_DESKTOP_SERVICE", mode)
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    flags = []

    def launch(*a, **kw):
        # The service is already reading its control pipe in another thread.
        assert kw.get("stdin") == subprocess.DEVNULL
        flags.append(kw.get("creationflags", 0))
        return SimpleNamespace(stdout="Sample text\f", returncode=0)

    monkeypatch.setattr(subprocess, "Popen", launch)
    monkeypatch.setattr(subprocess, "run", launch)
    ProcessSpawner().spawn(["misaka"], cwd=".")
    index._pdf_text_layer("paper.pdf")
    index._pdf_page_labels("paper.pdf")
    assert len(flags) >= 3 and set(flags) == {flag}
