"""Windows GUI child-process options, scoped to the bundled headless service."""
import os
import subprocess


def desktop_options() -> dict[str, int]:
    """Leave terminal workflows and non-Windows children untouched."""
    flag = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return {"creationflags": flag} if flag and os.environ.get("MISAKA_DESKTOP_SERVICE") == "1" else {}
