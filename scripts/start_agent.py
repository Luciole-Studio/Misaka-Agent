"""Select this checkout even when a linked development venv points at another one."""
import os
import sys
from pathlib import Path


def launch():
    root = Path(__file__).resolve().parents[1]
    if os.pathsep in str(root) or not (root / "misaka" / "__main__.py").is_file():
        raise SystemExit("无法定位当前工作树的 Misaka。")
    # Keep the caller's working directory for manuscript exports. The isolated
    # interpreter ignores PYTHONPATH, but child workers may run from a study.
    sys.path.insert(0, str(root))
    os.environ["PYTHONPATH"] = str(root)
    from misaka.__main__ import main

    return main()


if __name__ == "__main__":
    raise SystemExit(launch())
