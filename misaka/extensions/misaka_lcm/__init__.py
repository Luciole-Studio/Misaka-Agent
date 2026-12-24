"""MISAKA LCM: the project-scoped fork of hermes-lcm.

The upstream compression/retrieval implementation lives in vendor/ and native/;
MISAKA's project ownership, rebuildable storage and session provenance live in
host/. Upstream notices and pins remain intact. Namespaced imports at existing
host seams are the only relocation changes in the upstream Python sources.
"""
EXTENSION_NAME = "misaka_lcm"
BUILTIN = True

SESSION_KINDS = {"foreground", "dm", "card", "beast", "child", "bare"}

COMMAND = "lcm"


def command(argv):
    """Inspect LCM and run explicit history/backfill operators.

    ``misaka lcm ...`` runs before any session exists or the project layout is created: a dry run
    or a read-only operator must not bootstrap directories or open an engine first."""
    from .host.operators import main
    return main(argv)


def identity(spec) -> str:
    """Who this session is, as the rows it stores will say it: the address its mail goes by
    (``last-order``, or a Sister's name), with ``@<card>`` when it works a card, ``@<node>`` when
    it is a workflow node's Last Order, and ``/<agent id>`` when it is a sub-agent -- the id its parent's ``Agent`` call returned, since a
    sub-agent shares its parent's address. Upstream keeps this in each row's ``source`` -- its
    "which platform" -- and here "which platform" is "which agent", so ``lcm_grep(source=...)``
    narrows a project-wide search to one of them."""
    import os

    from misaka.core.wiring import sender_address

    if getattr(spec, "sender", None) is None and not getattr(spec, "role", None):
        return "misaka"
    address = sender_address(spec)
    if unit := getattr(spec, "task_id", None) or getattr(spec, "node", None):
        return f"{address}@{unit}"
    agent = os.environ.get("MISAKA_SUBAGENT_ID") if getattr(spec, "kind", None) == "child" else None
    return f"{address}/{agent}" if agent else address


def activate(spec):
    import os

    from .host import storage
    from .host.extension import register
    workspace = (os.environ.get(storage.PROJECT_ENV) if os.environ.get("MISAKA_SUBAGENT_ID") else None) or spec.workspace
    source = identity(spec)

    def register_for_session(harn):
        return register(harn, kind=spec.kind, workspace=workspace, source=source)

    return register_for_session


DESKTOP_FEATURE = "context_archive"


def desktop_api():
    """Offer a managed archive and the optional desktop maintenance backend."""
    from types import SimpleNamespace

    from .host import (
        capacity,
        config_bridge,
        context_engine,
        execution,
        repair,
        request_pages,
        settings,
        storage,
    )
    from .host.extension import context_prepare

    return SimpleNamespace(
        capability=COMMAND, payload_tokens=capacity.payload_tokens, context_prepare=context_prepare,
        config_bridge=config_bridge, context_engine=context_engine, execution=execution, repair=repair,
        request_pages=request_pages, settings=settings, storage=storage, vendor=_desktop_vendor,
    )


def _desktop_vendor(name):
    # The operator modules consult HOME on import. Load only for an explicit request.
    import importlib

    targets = {
        "lcm_command": ("command", None),
        "lcm_tools": ("tools", None),
        "presets": ("presets", None),
        "rebuild_assertions": ("assertion_rebuild", "rebuild_assertions"),
        "backup_database": ("maintenance", "backup_database"),
    }
    if name not in targets:
        raise AttributeError(name)
    module_name, attribute = targets[name]
    module = importlib.import_module(f".vendor.{module_name}", __name__)
    return module if attribute is None else getattr(module, attribute)
