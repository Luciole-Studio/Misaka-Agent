from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check-windows-footguns.py"
_SPEC = importlib.util.spec_from_file_location("check_windows_footguns", _SCRIPT)
assert _SPEC is not None and _SPEC.loader is not None
_MOD = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = _MOD
_SPEC.loader.exec_module(_MOD)


def _scan_snippet(tmp_path: Path, code: str) -> list[object]:
    target = tmp_path / "sample.py"
    target.write_text(code, encoding="utf-8")
    return _MOD.scan_file(target, _MOD.FOOTGUNS)


def test_fdopen_binary_and_encoded_calls_are_not_flagged(tmp_path: Path) -> None:
    for snippet in (
        'import os\nwith os.fdopen(os.open("a.bin", os.O_RDONLY), "rb") as f:\n    f.read()\n',
        'import os\nwith os.fdopen(3, mode="wb") as f:\n    f.write(b"x")\n',
        'import os\nwith os.fdopen(3, "r", encoding="utf-8") as f:\n    f.read()\n',
    ):
        assert _scan_snippet(tmp_path, snippet) == [], snippet


def test_fdopen_text_mode_without_encoding_is_flagged_even_with_tricky_context(tmp_path: Path) -> None:
    cases = (
        'import os\nwith os.fdopen(3, "r") as f:\n    f.read()\n',
        'import os\nwith os.fdopen(os.open("a.txt", os.O_RDONLY), "r") as f:\n    f.read()\n',
        'import os\nwith os.fdopen(os.open("a.txt", os.O_RDONLY)) as f:\n    f.read()\n',
        'import os\nwith os.fdopen(3, "r") as f:  # not mode="rb"\n    f.read()\n',
        'import os\nwith os.fdopen(3) as f:  # e.g., "rb"\n    f.read()\n',
        'import os\nwith os.fdopen(os.open(os.path.join(d, "bar"), os.O_RDONLY), "r") as f:\n    f.read()\n',
        'import os\nwith os.fdopen(os.open(os.path.join(d, "b.txt"), os.O_RDONLY), "r") as f:\n    f.read()\n',
        'import os\nf1, f2 = os.fdopen(3, "r"), open(p, "rb")\n',
    )
    for snippet in cases:
        hits = _scan_snippet(tmp_path, snippet)
        assert len(hits) == 1, f"Expected 1 hit for:\n{snippet}"
