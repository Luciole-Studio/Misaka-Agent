"""Share immutable research history within one run. Portable exports contain every row."""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
from contextlib import contextmanager
from pathlib import Path

from misaka.utils import atomic

_NODE = re.compile(r"(r_[0-9a-f]{10,32})--node-[A-Za-z0-9_.-]+")
_TARGET = 64 * 1024


def _store(path, header):
    folder = path.parent
    match = _NODE.fullmatch(folder.name)
    if not match or folder.parent.name != "research":
        return None
    # Only siblings of this run share history. No path is accepted from the descriptor.
    cwd = header.get("cwd")
    if not isinstance(cwd, str) or not cwd:
        return None
    project = hashlib.sha256(cwd.encode("utf-8")).hexdigest()[:24]
    root = folder.parent / (".history-" + match[1] + "-" + project)
    if root.is_symlink() or root.is_junction() or root.resolve().parent != folder.parent.resolve():
        raise OSError("Invalid research history directory")
    return root


def _read_chunk(root, key):
    if not isinstance(key, str) or re.fullmatch("[0-9a-f]{64}", key) is None:
        raise OSError("Invalid research history key")
    path = root / (key + ".prefix")
    if path.is_symlink() or path.resolve().parent != root.resolve() or not path.is_file():
        raise OSError("Missing research history block")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != key or not data.endswith(b"\n"):
        raise OSError("Research history block failed validation")
    return data


def _chunks(body):
    start = 0
    while start < len(body):
        end = body.find(b"\n", start + _TARGET - 1)
        if end < 0:
            end = len(body) - 1
        yield body[start:end+1]
        start = end+1


def fork_text(path, header, inherited, labels):
    from misaka.core.session_manager import _dump_jsonl

    prefix = _dump_jsonl(inherited)
    first, tail = _dump_jsonl([header]), _dump_jsonl(labels)
    try:
        root = _store(Path(path), header)
        if root is not None and len(prefix.encode("utf-8")) >= _TARGET:
            root.mkdir(mode=0o700, exist_ok=True)
            keys = []
            for chunk in _chunks(prefix.encode("utf-8")):
                key = hashlib.sha256(chunk).hexdigest()
                dest = root / (key + ".prefix")
                if not os.path.lexists(dest):
                    atomic.write_bytes(dest, chunk, mode=0o600)
                if _read_chunk(root, key) != chunk:
                    raise OSError("Failed to persist research history")
                keys.append(key)
            descriptor = {"type":"shared_prefix", "version":1, "chunks":keys}
            return first + json.dumps(descriptor, separators=(",", ":")) + "\n" + tail
    except OSError:
        # A failed optimization must leave a writable, self-contained branch.
        pass
    return first + prefix + tail


@contextmanager
def open_log(path, *, reader=open):
    """Resolve the logical JSONL view, preserving ordinary file streaming."""
    with reader(path, "rb") as handle:
        path = Path(path)
        header = handle.readline()
        second = handle.readline(96)
        if b'"shared_prefix"' not in second:
            handle.seek(0)
            yield handle
            return
        if not second.endswith(b"\n"):
            second += handle.readline()
        try:
            descriptor = json.loads(second)
        except (ValueError, RecursionError):
            descriptor = None
        if not isinstance(descriptor, dict) or descriptor.get("type") != "shared_prefix":
            if second.startswith(b'{"type":"shared_prefix"'):
                raise OSError("Incomplete research history reference")
            handle.seek(0)
            yield handle
            return
        owner = json.loads(header)
        root = _store(path, owner) if isinstance(owner, dict) else None
        keys = descriptor.get("chunks")
        if (root is None or descriptor.get("version") != 1 or not isinstance(keys, list)
                or not keys or len(keys) > 16384 or not all(isinstance(k, str) for k in keys)
                or len(set(keys)) != len(keys)):
            raise OSError("Invalid research history reference")
        with io.BytesIO() as logical:
            logical.write(header)
            for key in keys:
                logical.write(_read_chunk(root, key))
            logical.write(handle.read())
            logical.seek(0)
            yield logical


def read_bytes(path):
    with open_log(path) as log:
        return log.read()


def export_jsonl(source, destination):
    from misaka.core.session_manager import SessionManager, _dump_jsonl

    session = SessionManager.open(str(source))
    raw = _dump_jsonl([session.getHeader(), *session.getEntries()]).encode("utf-8")
    with open(destination, "xb", opener=lambda name, flags: os.open(name, flags, 0o600)) as out:
        out.write(raw)
    return str(destination)
