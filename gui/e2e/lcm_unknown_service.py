"""Run the real service while making one backup result intentionally ambiguous."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(sys.argv[2]).resolve()))

from misaka.serve import lcm

_original = lcm._execute


def _interrupted_backup(app, command, spec, plan, runtime):
    if spec.name == "lcm.backup":
        raise OSError("synthetic interrupted backup")
    return _original(app, command, spec, plan, runtime)


lcm._execute = _interrupted_backup

from misaka.cli.app import main

raise SystemExit(main(["serve", "--desktop", "--ui-dir", sys.argv[1]]))
