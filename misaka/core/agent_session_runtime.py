"""Runtime host for replacing and managing coding-agent sessions."""

from __future__ import annotations

import asyncio
import os
import stat
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from functools import wraps
from pathlib import Path
from typing import Any, NotRequired, Protocol, TypedDict

from misaka.core.agent_session_services import (
    AgentSessionRuntimeDiagnostic,
    AgentSessionServices,
    CreateAgentSessionFromServicesOptions,
    CreateAgentSessionServicesOptions,
    createAgentSessionFromServices,
    createAgentSessionServices,
)
from misaka.core.extensions.runner import emitSessionShutdownEvent
from misaka.core.session_cwd import (
    MissingSessionCwdError,
    SessionCwdIssue,
    assertSessionCwdExists,
)
from misaka.core.session_manager import (
    NewSessionOptions,
    SessionManager,
)
from misaka.core.session_write_lock import SessionWriteLock
from misaka.utils import atomic
from misaka.utils.async_lifecycle import settle
from misaka.utils.paths import resolvePath


class ContextCarryUnsupportedError(RuntimeError):
    """An explicit carry request was not accepted; the current owner is intact."""


class ExtensionRunnerLike(Protocol):
    def hasHandlers(self, event: str) -> bool: ...

    async def emit(self, event: Any) -> Any: ...


class SessionManagerLike(Protocol):
    def getCwd(self) -> str: ...

    def getSessionDir(self) -> str: ...

    def getSessionFile(self) -> str | None: ...

    def isPersisted(self) -> bool: ...

    def newSession(self, options: NewSessionOptions | None = None) -> str | None: ...

    def createBranchedSession(self, leafId: str) -> str | None: ...

    def getEntry(self, id: str) -> dict[str, Any] | None: ...

    def writerFor(self, path: str) -> SessionWriteLock | None: ...

    def transferWriter(self, replacement: SessionManager) -> bool: ...

    def clearedCopy(self) -> SessionManager: ...


class AgentStateLike(Protocol):
    messages: list[Any]


class AgentLike(Protocol):
    state: AgentStateLike


class AgentSessionLike(Protocol):
    extensionRunner: ExtensionRunnerLike
    sessionFile: str | None
    sessionManager: SessionManagerLike
    agent: AgentLike

    async def abort(self) -> None: ...

    def dispose(self) -> None: ...

    def createReplacedSessionContext(self) -> Any: ...


@dataclass(slots=True)
class CreateAgentSessionRuntimeResult:
    session: AgentSessionLike
    services: AgentSessionServices
    diagnostics: list[AgentSessionRuntimeDiagnostic] = field(default_factory=list)
    extensionsResult: Any = None
    modelFallbackMessage: str | None = None


class CreateAgentSessionRuntimeOptions(TypedDict):
    cwd: str
    agentDir: str
    sessionManager: SessionManager
    sessionStartEvent: NotRequired[dict[str, Any]]
    projectTrustContext: NotRequired[dict[str, Any]]


CreateAgentSessionRuntimeFactory = Callable[
    [CreateAgentSessionRuntimeOptions],
    Awaitable[CreateAgentSessionRuntimeResult],
]


class SessionImportFileNotFoundError(Exception):
    def __init__(self, filePath: str) -> None:
        super().__init__(f"File not found: {filePath}")
        self.name = "SessionImportFileNotFoundError"
        self.filePath = filePath


def extractUserMessageText(content: str | list[dict[str, Any]]) -> str:
    if isinstance(content, str):
        return content
    return "".join(
        part["text"]
        for part in content
        if part.get("type") == "text" and isinstance(part.get("text"), str)
    )


def _exclusiveSessionChange(method):
    @wraps(method)
    async def run(self, *args, **kwargs):
        if self._disposed or self._closing or self._transition.locked():
            return {"cancelled": True}
        async with self._transition:
            self._transitionOwner = asyncio.current_task()
            try:
                return await method(self, *args, **kwargs)
            finally:
                self._transitionOwner = None
    return run


class AgentSessionRuntime:
    def __init__(
        self,
        session: AgentSessionLike,
        services: AgentSessionServices,
        createRuntime: CreateAgentSessionRuntimeFactory,
        diagnostics: list[AgentSessionRuntimeDiagnostic] | None = None,
        modelFallbackMessage: str | None = None,
    ) -> None:
        self._session = session
        self._services = services
        self.createRuntime = createRuntime
        self._diagnostics = list(diagnostics or [])
        self._modelFallbackMessage = modelFallbackMessage
        self.rebindSession: Callable[[AgentSessionLike], Awaitable[None]] | None = None
        self.beforeSessionInvalidate: Callable[[], None] | None = None
        self._disposed = False
        self._closing = 0
        self._transition = asyncio.Lock()
        self._transitionOwner: asyncio.Task | None = None

    @property
    def services(self) -> AgentSessionServices:
        return self._services

    @property
    def session(self) -> AgentSessionLike:
        return self._session

    @property
    def cwd(self) -> str:
        return self._services.cwd

    @property
    def diagnostics(self) -> tuple[AgentSessionRuntimeDiagnostic, ...]:
        return tuple(self._diagnostics)

    @property
    def modelFallbackMessage(self) -> str | None:
        return self._modelFallbackMessage

    def setRebindSession(
        self,
        rebindSession: Callable[[AgentSessionLike], Awaitable[None]] | None = None,
    ) -> None:
        self.rebindSession = rebindSession

    def setBeforeSessionInvalidate(
        self,
        beforeSessionInvalidate: Callable[[], None] | None = None,
    ) -> None:
        self.beforeSessionInvalidate = beforeSessionInvalidate

    async def emitBeforeSwitch(
        self,
        reason: str,
        targetSessionFile: str | None = None,
    ) -> dict[str, bool]:
        runner = self.session.extensionRunner
        if not runner.hasHandlers("session_before_switch"):
            return {"cancelled": False}

        result = await runner.emit(
            {
                "type": "session_before_switch",
                "reason": reason,
                "targetSessionFile": targetSessionFile,
            }
        )
        return {"cancelled": _result_flag(result, "cancel", False) is True}

    async def emitBeforeFork(
        self,
        entryId: str,
        options: dict[str, Any],
    ) -> dict[str, bool]:
        runner = self.session.extensionRunner
        event = {
            "type": "session_before_fork",
            "entryId": entryId,
            **options,
        }
        if not runner.hasHandlers("session_before_fork"):
            return {"cancelled": False}

        result = await runner.emit(event)
        return {"cancelled": _result_flag(result, "cancel", False) is True}

    async def teardownCurrent(self, reason: str, targetSessionFile: str | None = None,
                              *, carryTo: SessionManager | None = None,
                              transferTo: SessionManager | None = None) -> bool:
        # Settle any active response first so the aborted turn (including tool
        # results) is persisted to the outgoing session before it is replaced.
        await self.session.abort()
        if carryTo is not None:
            result = await self.session.extensionRunner.emit({
                "type": "session_context_carry", "sessionManager": carryTo,
            })
            if not result or not result.get("handled"):
                raise ContextCarryUnsupportedError("The active context engine does not support explicit carry-over")
        shutdown_event = {
            "type": "session_shutdown",
            "reason": reason,
            "targetSessionFile": targetSessionFile,
            **({"contextCarried": True} if carryTo is not None else {}),
        }
        await emitSessionShutdownEvent(self.session.extensionRunner, shutdown_event)
        if self.beforeSessionInvalidate is not None:
            self.beforeSessionInvalidate()
        transferred = transferTo is not None and self.session.sessionManager.transferWriter(transferTo)
        self.session.dispose()
        return transferred

    async def _replaceSession(
        self, manager: SessionManager, reason: str, *, carry: bool = False, clear: bool = False,
        projectTrustFactory: Any = None,
    ) -> None:
        previous = self.session.sessionFile
        try:
            assertSessionCwdExists(manager, self.cwd)
            manager.reserveWriter()
            trust = {"projectTrustContext": projectTrustFactory(manager.getCwd())} if callable(projectTrustFactory) else {}
            transferred = await self.teardownCurrent(
                reason, manager.getSessionFile(), carryTo=manager if carry else None, transferTo=manager,
            )
            if transferred and not clear:
                # Aborting and shutdown hooks may have saved entries since the
                # preflight read. Read the final state while holding the same lock.
                manager.reloadWriter()
            result = await self.createRuntime({
                "cwd": manager.getCwd(),
                "agentDir": self.services.agentDir,
                "sessionManager": manager,
                "sessionStartEvent": {"type": "session_start", "reason": reason, "previousSessionFile": previous},
                **trust,
            })
            if clear and manager.isPersisted():
                try:
                    manager.rewrite_file()
                    manager.flushed = True
                except BaseException:
                    result.session.dispose()
                    raise
            self.apply(result)
        except BaseException:
            manager.closeWriter()
            raise

    def apply(self, result: CreateAgentSessionRuntimeResult) -> None:
        self._session = result.session
        self._services = result.services
        self._diagnostics = list(result.diagnostics)
        self._modelFallbackMessage = result.modelFallbackMessage

    async def finishSessionReplacement(
        self,
        withSession: Callable[[Any], Awaitable[None]] | None = None,
    ) -> None:
        if self.rebindSession is not None:
            await self.rebindSession(self.session)
        if withSession is not None:
            await withSession(self.session.createReplacedSessionContext())

    @_exclusiveSessionChange
    async def switchSession(
        self,
        sessionPath: str,
        options: dict[str, Any] | None = None,
    ) -> dict[str, bool]:
        before_result = await self.emitBeforeSwitch("resume", sessionPath)
        if before_result["cancelled"]:
            return before_result

        session_manager = SessionManager.openWritable(
            sessionPath,
            None,
            options.get("cwdOverride") if options else None,
            writer_lock=self.session.sessionManager.writerFor(sessionPath),
        )
        await self._replaceSession(
            session_manager, "resume", projectTrustFactory=options.get("projectTrustContextFactory") if options else None,
        )
        await self.finishSessionReplacement(options.get("withSession") if options else None)
        return {"cancelled": False}

    @_exclusiveSessionChange
    async def newSession(self, options: dict[str, Any] | None = None) -> dict[str, bool]:
        if not options or not options.get('carryOverContext'):
            return await self._newSession(options)
        # Once DAG ownership moves, cancellation must not leave the old native
        # runtime installed. Finish the replacement before returning cancellation.
        result, cancelled = await settle(asyncio.create_task(self._newSession(options)))
        if cancelled is not None:
            raise cancelled
        return result

    async def _newSession(self, options: dict[str, Any] | None = None) -> dict[str, bool]:
        before_result = await self.emitBeforeSwitch("new")
        if before_result["cancelled"]:
            return before_result

        session_dir = self.session.sessionManager.getSessionDir()
        session_manager = (
            SessionManager.create(self.cwd, session_dir)
            if self.session.sessionManager.isPersisted()
            else SessionManager.inMemory(self.cwd)
        )
        if options and options.get("parentSession"):
            session_manager.newSession(NewSessionOptions(parentSession=options["parentSession"]))

        await self._replaceSession(session_manager, "new", carry=bool(options and options.get("carryOverContext")))
        if options and callable(options.get("setup")):
            await options["setup"](self.session.sessionManager)
            self.session.refreshContext()
        await self.finishSessionReplacement(options.get("withSession") if options else None)
        return {"cancelled": False}

    @_exclusiveSessionChange
    async def clearSession(self) -> dict[str, bool]:
        before_result = await self.emitBeforeSwitch("new")
        if before_result["cancelled"]:
            return before_result
        await self._replaceSession(self.session.sessionManager.clearedCopy(), "new", clear=True)
        await self.finishSessionReplacement()
        return {"cancelled": False}

    @_exclusiveSessionChange
    async def fork(
        self,
        entryId: str,
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        position = options.get("position", "before") if options else "before"
        before_result = await self.emitBeforeFork(entryId, {"position": position})
        if before_result["cancelled"]:
            return {"cancelled": True}

        selected_entry = self.session.sessionManager.getEntry(entryId)
        if not selected_entry:
            raise ValueError("Invalid entry ID for forking")

        selected_text: str | None = None
        if position == "at":
            target_leaf_id = str(selected_entry["id"])
        else:
            if (
                selected_entry.get("type") != "message"
                or _message_role(selected_entry.get("message")) != "user"
            ):
                raise ValueError("Invalid entry ID for forking")
            target_leaf_id = selected_entry.get("parentId")
            selected_text = extractUserMessageText(_message_content(selected_entry.get("message")))

        previous_session_file = self.session.sessionFile
        if self.session.sessionManager.isPersisted():
            current_session_file = self.session.sessionFile
            if not current_session_file:
                raise RuntimeError("Persisted session is missing a session file")
            session_dir = self.session.sessionManager.getSessionDir()
            if not target_leaf_id:
                session_manager = SessionManager.create(self.cwd, session_dir)
                session_manager.newSession(NewSessionOptions(parentSession=current_session_file))
            else:
                if not os.path.exists(current_session_file):
                    raise RuntimeError(
                        "This session has not been saved yet. Send a message before cloning or forking it."
                    )
                session_manager = SessionManager.open(current_session_file, session_dir)
                forked_session_path = session_manager.createBranchedSession(str(target_leaf_id))
                if not forked_session_path:
                    raise RuntimeError("Failed to create forked session")

            await self._replaceSession(session_manager, "fork")
            await self.finishSessionReplacement(options.get("withSession") if options else None)
            return {"cancelled": False, "selectedText": selected_text}

        session_manager = self.session.sessionManager
        await self.teardownCurrent("fork", session_manager.getSessionFile())
        if not target_leaf_id:
            session_manager.newSession(NewSessionOptions(parentSession=previous_session_file))
        else:
            session_manager.createBranchedSession(str(target_leaf_id))
        self.apply(
            await self.createRuntime(
                {
                    "cwd": self.cwd,
                    "agentDir": self.services.agentDir,
                    "sessionManager": session_manager,
                    "sessionStartEvent": {
                        "type": "session_start",
                        "reason": "fork",
                        "previousSessionFile": previous_session_file,
                    },
                }
            )
        )
        await self.finishSessionReplacement(options.get("withSession") if options else None)
        return {"cancelled": False, "selectedText": selected_text}

    @_exclusiveSessionChange
    async def importFromJsonl(
        self,
        inputPath: str,
        cwdOverride: str | None = None,
    ) -> dict[str, bool]:
        resolved_path = resolvePath(inputPath)
        if not os.path.isfile(resolved_path):
            raise SessionImportFileNotFoundError(resolved_path)

        # Parse a source-safe snapshot before hooks, copies, or runtime replacement.
        try:
            source_manager = await asyncio.to_thread(
                SessionManager.openInMemory,
                resolved_path,
                cwdOverride,
            )
        except FileNotFoundError as error:
            raise SessionImportFileNotFoundError(resolved_path) from error
        if not Path(source_manager.getCwd()).exists():
            raise MissingSessionCwdError(
                SessionCwdIssue(
                    sessionCwd=source_manager.getCwd(),
                    fallbackCwd=self.cwd,
                    sessionFile=resolved_path,
                )
            )

        if not self.session.sessionManager.isPersisted():
            before_result = await self.emitBeforeSwitch("resume")
            if before_result["cancelled"]:
                return before_result
            session_manager = source_manager
        else:
            session_dir = self.session.sessionManager.getSessionDir()
            if not session_dir:
                raise RuntimeError("Persisted session is missing its session directory")

            try:
                source_stat = os.lstat(resolved_path)
                source_is_owned = (
                    stat.S_ISREG(source_stat.st_mode)
                    and source_stat.st_nlink == 1
                    and stat.S_IMODE(source_stat.st_mode) == 0o600
                    and os.path.samefile(os.path.dirname(resolved_path), session_dir)
                )
            except OSError:
                source_is_owned = False

            destination_path = (
                resolved_path
                if source_is_owned
                else os.path.join(session_dir, f"import-{uuid.uuid4().hex}.jsonl")
            )
            before_result = await self.emitBeforeSwitch("resume", destination_path)
            if before_result["cancelled"]:
                return before_result

            os.makedirs(session_dir, mode=0o700, exist_ok=True)
            os.chmod(session_dir, 0o700)
            if destination_path == resolved_path:
                session_manager = SessionManager.openWritable(
                    destination_path, session_dir, cwdOverride,
                    writer_lock=self.session.sessionManager.writerFor(destination_path),
                )
            else:
                session_manager = await self._importCopy(resolved_path, destination_path, session_dir, cwdOverride)

        await self._replaceSession(session_manager, "resume")
        await self.finishSessionReplacement()
        return {"cancelled": False}

    async def _importCopy(self, source: str, destination: str, directory: str, cwd: str | None) -> SessionManager:
        from misaka.core.session_history import read_bytes
        payload = await asyncio.to_thread(read_bytes, source)
        writer = SessionWriteLock.acquire(destination)
        created = False
        try:
            if os.path.exists(destination):
                raise FileExistsError(destination)
            _, cancelled = await settle(asyncio.create_task(
                asyncio.to_thread(atomic.write_bytes, destination, payload, mode=0o600),
            ))
            created = True
            if cancelled is not None:
                raise cancelled
            return SessionManager.openWritable(destination, directory, cwd, writer_lock=writer, take_lock=True)
        except BaseException:
            try:
                if created:
                    os.unlink(destination)
            except OSError:
                pass
            finally:
                writer.close()
            raise

    async def dispose(self) -> None:
        if self._disposed:
            return
        if self._transitionOwner is asyncio.current_task():
            raise RuntimeError("Cannot close the window from inside a session replacement.")
        self._closing += 1
        try:
            async with self._transition:
                if self._disposed:
                    return
                self._disposed = True
                try:
                    await self.session.abort()
                    await emitSessionShutdownEvent(
                        self.session.extensionRunner, {"type": "session_shutdown", "reason": "quit"},
                    )
                finally:
                    try:
                        if self.beforeSessionInvalidate is not None:
                            self.beforeSessionInvalidate()
                    finally:
                        self.session.dispose()
        finally:
            self._closing -= 1


async def createAgentSessionRuntime(
    createRuntime: CreateAgentSessionRuntimeFactory,
    options: CreateAgentSessionRuntimeOptions,
) -> AgentSessionRuntime:
    manager = options["sessionManager"]
    manager.reserveWriter()
    try:
        assertSessionCwdExists(manager, options["cwd"])
        result = await createRuntime(options)
    except BaseException:
        manager.closeWriter()
        raise
    return AgentSessionRuntime(
        result.session,
        result.services,
        createRuntime,
        result.diagnostics,
        result.modelFallbackMessage,
    )


def _message_role(message: Any) -> str | None:
    if isinstance(message, dict):
        role = message.get("role")
    else:
        role = getattr(message, "role", None)
    return role if isinstance(role, str) else None


def _message_content(message: Any) -> str | list[dict[str, Any]]:
    if isinstance(message, dict):
        return message.get("content", "")
    return getattr(message, "content", "")


def _result_flag(result: Any, name: str, default: Any = None) -> Any:
    if isinstance(result, dict):
        return result.get(name, default)
    return getattr(result, name, default)



__all__ = [
    "AgentSessionRuntime",
    "AgentSessionRuntimeDiagnostic",
    "AgentSessionServices",
    "CreateAgentSessionFromServicesOptions",
    "CreateAgentSessionRuntimeFactory",
    "CreateAgentSessionRuntimeResult",
    "CreateAgentSessionServicesOptions",
    "SessionImportFileNotFoundError",
    "createAgentSessionFromServices",
    "createAgentSessionRuntime",
    "createAgentSessionServices",
]
