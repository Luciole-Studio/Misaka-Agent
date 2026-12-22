"""The agents' side of the home's rule about who writes where.

Inside the home an agent owns ``shared`` and the directories its session was handed; the rest
belongs to the program and the user (:func:`misaka.config.home.agent_may_write`). Before there
was a rule, Last Order and the Sisters filed whatever they needed at the top of the home --
``skill-library``, ``audits``, a ``state`` of their own -- and cards then cited those places by
absolute path, so nobody could tell a program directory from something an agent had left.

Two halves, because the tools differ in what can be known about them:

* ``write``, ``edit`` and ``office`` name their target, so an unattended session is simply
  refused (:func:`refusal`), in :meth:`HomeGuard.tool_call`, where those targets are resolved.
  A session with a person in it is left alone: she may have been asked to edit a setting. The
  same check refuses a worker rewriting the project's context files and anyone changing what a
  workflow's run froze (:func:`misaka.core.platform.owners.frozen_refusal`).
* A shell command does not say what it writes, and guessing would refuse honest reads -- the
  mistake of 2026-09-18 (B23). So nothing is refused: after each command the top of the home is
  compared with the layout table, and a new stray name is reported back on that very result,
  where the model can still move it.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from types import SimpleNamespace

from misaka.config import home
from misaka.core.wiring import KINDS
from misaka.utils.values import read_field

_GRANTS = ("MISAKA_TASK_OUTPUT_DIR", "MISAKA_SUBAGENT_MEMORY_DIR")
_SHELLS = frozenset({"bash", "powershell"})
_WORKER_KINDS = frozenset({"card", "beast", "child"})
_PATH_KINDS = frozenset({"foreground", "dm", "card", "child"})

SESSION_KINDS = KINDS


def refusal(target: str, workspace: str, kind: str) -> str | None:
    """Why an unattended session's file tool may not write ``target``, or None."""
    if kind == "foreground":
        return None
    if home.agent_may_write(target, (workspace, *(os.environ.get(name) for name in _GRANTS))):
        return None
    return (f"{home.display(target)} is inside the MISAKA home, which belongs to the program: there, "
            f"only {home.display(home.path('shared'))} and this session's own workspace may be written. "
            f"Material that several cards need goes under {home.display(home.path('shared'))}; a card's own "
            "work goes in its project folder.")


def _is_context_file_above(target, workspace):
    """Whether ``target`` is a file a session in ``workspace`` loads as its instructions: a context
    file name in the workspace or a folder above it (issue #10 audit, H4: a card could rewrite
    PROJECT.md, and every later session of the project took it as its brief)."""
    from misaka.core.resource_loader import CONTEXT_FILE_NAMES
    target = home.folded(target)
    if target.name not in {home.fold(name) for name in CONTEXT_FILE_NAMES}:
        return False
    here = home.folded(workspace)
    return here == target.parent or target.parent in here.parents


class HomeGuard:
    """Refuses a file tool's write where this session may not write, and reports a name a shell
    command left at the top of the home, once, on that command's result."""

    def __init__(self, kind="foreground", workspace=None, *, guard_paths=False, report_strays=True,
                 card_file_scope=None):
        self.tools = []
        self._kind = kind
        self._workspace = workspace or os.getcwd()
        self._guard_paths = guard_paths
        self._report_strays = report_strays
        self._card_file_scope = card_file_scope
        self._seen = set(home.strays())

    def _refusal(self, path):
        """Why this session's file tool may not write ``path``, or None."""
        from misaka.core.platform import owners
        from misaka.core.tools.path_utils import resolveToCwd

        target = os.path.realpath(resolveToCwd(str(path or ""), self._workspace))
        if self._kind in _WORKER_KINDS and _is_context_file_above(target, self._workspace):
            return ("PROJECT.md, AGENTS.md and CLAUDE.md here are what every later session in this "
                    "project reads as its instructions; a Sister or sub-agent does not change them. "
                    "Tell Last Order what should change.")
        return refusal(target, self._workspace, self._kind) or owners.frozen_refusal(target)

    def _read_target(self, path):
        try:
            target = Path(path).resolve(strict=True)
            if self._card_file_scope.allows_read(target) and target.is_file():
                return target
        except (OSError, RuntimeError, ValueError):
            pass
        raise ValueError("Read a declared local input or the deliverable shown in the card contract.")

    def _write_target(self, path):
        from misaka.core.network.card_contract import local_output

        scope = self._card_file_scope
        target = Path(scope.output)
        if Path(path) != target:
            raise ValueError(f"Write only the card's deliverable at {scope.output}.")
        local_output(self._workspace, target.parent, target.name, scope.inputs)
        if reason := self._refusal(target):
            raise ValueError(reason)
        return target

    def configure_tool_options(self, options):
        if self._card_file_scope is None:
            return
        from misaka.core.tools.edit import defaultEditOperations
        from misaka.core.tools.read import defaultReadOperations
        from misaka.utils import atomic

        async def access_read(path):
            target = await asyncio.to_thread(self._read_target, path)
            await defaultReadOperations.access(str(target))

        from functools import lru_cache

        @lru_cache(maxsize=1)
        def render_pdf(target, fingerprint):
            from misaka.core.documents import index

            pages = index._pdf_text_layer(str(target))
            if not pages or not any(page.strip() for page in pages):
                raise ValueError("No readable PDF text layer. Request an authorized transcript or page images.")
            if self._read_target(target) != target or index.sha256_file(target) != fingerprint:
                raise ValueError("The PDF changed during extraction. Read the current edition again.")
            return "\n".join(
                f"[PDF page {i}]\n{page.rstrip() or '[No text on this page]'}"
                for i, page in enumerate(pages, 1)
            )

        def open_text(path):
            import io

            from misaka.core.documents import index
            from misaka.core.tools._common import MAX_WHOLE_READ_BYTES, regular_file

            target = self._read_target(path)
            if target.suffix.lower() != ".pdf":
                return defaultReadOperations.openText(str(target))
            if regular_file(str(target)).st_size > MAX_WHOLE_READ_BYTES:
                raise ValueError("The PDF exceeds the whole-file limit. Request a smaller selection of pages.")
            return io.StringIO(render_pdf(target, index.sha256_file(target)))

        def replace(path, content):
            atomic.write_text(self._write_target(path), content)

        async def write(path, content):
            await asyncio.to_thread(replace, path, content)

        def ensure_parent(path):
            target = Path(self._card_file_scope.output)
            if Path(path) != target.parent:
                raise ValueError(f"Write only the card's deliverable at {target}.")
            self._write_target(target).parent.mkdir(parents=True, exist_ok=True)

        async def mkdir(path):
            await asyncio.to_thread(ensure_parent, path)

        async def access_edit(path):
            target = await asyncio.to_thread(self._write_target, path)
            await defaultEditOperations.access(str(target))

        async def read_edit(path):
            target = await asyncio.to_thread(self._write_target, path)
            return await defaultEditOperations.readFile(str(target))

        options.setdefault("read", {})["operations"] = SimpleNamespace(
            **{**vars(defaultReadOperations), "access": access_read, "openText": open_text})
        options.setdefault("write", {})["operations"] = SimpleNamespace(writeFile=write, mkdir=mkdir)
        options.setdefault("edit", {})["operations"] = SimpleNamespace(
            access=access_edit, readFile=read_edit, writeFile=write)

    async def tool_call(self, event, ctx=None):
        if not self._guard_paths:
            return None
        tool = str(read_field(event, "toolName", "") or "")
        args = read_field(event, "input", None)
        args = args if isinstance(args, dict) else {}
        if self._card_file_scope is not None and tool not in self._card_file_scope.tools:
            return {"block": True, "reason": "Use the local work tools listed in the card's session."}
        if self._card_file_scope is not None and tool in {"read", "write", "edit"}:
            from misaka.core.tools.path_utils import resolveReadPath, resolveToCwd

            path = str(args.get("path") or "")
            cwd = read_field(ctx, "cwd", None) or self._workspace
            try:
                resolved = resolveToCwd(path, cwd)
                if tool == "read":
                    target = self._read_target(resolveReadPath(path, cwd))
                    if target != Path(resolved):
                        return {"updatedInput": {**args, "path": str(target)}}
                else:
                    target = self._write_target(resolved)
                    if tool == "edit" and not target.is_file():
                        raise ValueError(f"The card deliverable does not exist at {target}. Use write to create it.")
            except (OSError, RuntimeError, ValueError) as error:
                return {"block": True, "reason": str(error)}
            return None
        prepared = None
        if tool == "office":
            from misaka.core.tools._office.paths import output_paths
            from misaka.core.tools.office import prepare_office_input
            parsed, path, ops = prepare_office_input(args, self._workspace)
            prepared = {"path": path, "ops": ops, "overwrite": parsed.overwrite}
            reason = next(filter(None, (self._refusal(target) for target in output_paths(path, ops))), None)
        elif tool in ("write", "edit"):
            reason = self._refusal(args.get("path"))
        else:
            return None
        if reason:
            return {"block": True, "reason": reason}
        return {"updatedInput": prepared} if prepared is not None else None

    async def tool_result(self, event, ctx=None):
        if not self._report_strays or read_field(event, "toolName") not in _SHELLS:
            return None
        found = [name for name in home.strays() if name not in self._seen]
        if not found:
            return None
        self._seen.update(found)
        shared = home.display(home.path("shared"))
        note = (f"[MISAKA home] This command left {', '.join(found)} at the top of {home.display()}. That "
                f"directory belongs to the program; only {shared} is yours there. Move it under {shared} "
                "(or into the project folder) and refer to it by its new path.")
        content = list(read_field(event, "content", None) or [])
        return {"content": [*content, {"type": "text", "text": note}]}


def part(spec):
    from misaka.config.profiles import is_last_order
    from misaka.core.wiring import effective_kind

    kind = effective_kind(spec)
    guard_paths = kind in _PATH_KINDS or (kind == "bare" and is_last_order(spec.profile_dir))
    if kind == "bare" and not guard_paths:
        return None
    return HomeGuard(spec.kind, spec.workspace, guard_paths=guard_paths, report_strays=kind != "bare",
                     card_file_scope=spec.card_file_scope)


__all__ = ["HomeGuard", "part", "refusal"]
