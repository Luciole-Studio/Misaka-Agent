"""Reading mode: read materials closely with Last Order, a question at a time.

Last Order leads; for each reading action (overview, reconstruct, presuppose, transform, compare,
translate, reread, generate) a study reader works with that action's method, in a session of its
own that a line of reading keeps. Lines fork under different lenses, are compared, and send the
reader back to earlier material; the reading graph records where each understanding came from.
A port of PR #12 to MISAKA's own engine.

- ``/read`` in Last Order's window, and the window as the reading's leader: :mod:`.window`
- ``misaka read``: :mod:`.cli`
- the operations and the study readers: :mod:`.engine`
- the reading's graph, in the board's database: :mod:`.store`; what it leaves in the project: :mod:`.views`
- materials: :mod:`.materials`; everything the models read: :mod:`.prompts` and ``methods/``

A bundled extension that can be switched off: ``"extensions": ["-builtin:reading"]`` in settings.
"""

from __future__ import annotations

EXTENSION_NAME = "reading"
BUILTIN = True
ROLES = {"last_order"}
SESSION_KINDS = {"foreground"}
COMMAND = "read"
DESKTOP_FEATURE = "reading"


def desktop_api():
    """Only the material and graph operations intended for the local service."""
    from types import SimpleNamespace

    from . import bounded, engine, materials, store, views

    return SimpleNamespace(
        bounded=bounded,
        add=materials.add,
        open_reading=engine.open_reading,
        find=engine.find,
        graph_data=views.graph_data,
        same_path=store.same_path,
        error=store.ReadingError,
    )


def command(argv):
    """Co-read materials with a question: open, act, fork, compare, reread, graph, chat."""
    from .cli import main

    return main(argv)


def activate(_spec):
    from .window import register

    return register
