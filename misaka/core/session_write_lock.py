"""Exclusive write access to a session, independent of its replaceable JSONL."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import BinaryIO, Self

from misaka.config import home
from misaka.utils.file_lock import lock_fd


class SessionWriteConflictError(RuntimeError):
    def __init__(self, path: str, detail: str = "Session is already open for writing") -> None:
        super().__init__(
            f"{detail}: {path}. Close the writer or open the session read-only "
            f'(e.g. `misaka chat -c --read-only` or `misaka chat --read-only --session "{path}"`).'
        )


class SessionWriteLock:
    def __init__(self, key: Path, handle: BinaryIO) -> None:
        self._key = key
        self._handle = handle

    @classmethod
    def acquire(cls, path: str) -> SessionWriteLock:
        real = os.path.realpath(path)
        key = home.folded(real)
        digest = hashlib.sha256(os.fsencode(key)).hexdigest()
        # A stable name lets all contenders lock the same file, including after
        # the transcript is atomically replaced. Closing releases the lock. The
        # file lives with the other run locks, not beside the transcripts, so a
        # session directory only ever holds sessions.
        lock_path = home.path("locks") / f"session-{digest}.lock"
        try:
            os.makedirs(lock_path.parent, exist_ok=True)
            fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
        except OSError as error:
            raise SessionWriteConflictError(path, f"Cannot open the session write lock ({error.strerror})") from error
        try:
            os.set_inheritable(fd, False)
            if not lock_fd(fd, blocking=False):
                raise SessionWriteConflictError(path)
            return cls(key, os.fdopen(fd, "r+b"))
        except BaseException:
            os.close(fd)
            raise

    @property
    def active(self) -> bool:
        return not self._handle.closed

    def holds(self, path: str) -> bool:
        return self.active and self._key == home.folded(path)

    def close(self) -> None:
        self._handle.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()
