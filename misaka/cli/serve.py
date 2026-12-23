"""Opt-in local service entry. Desktop readiness travels over a private pipe."""

import json
import os
import socket
import stat
import sys
import threading
from pathlib import Path


def _control_pipe(stream) -> bool:
    if stream is None:
        return False
    try:
        mode = os.fstat(stream.fileno()).st_mode
    except (OSError, ValueError):
        return False
    # libuv can back child stdio with a local socket pair on Unix.
    return stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode)


def _watch_parent(server):
    """Exit if the shell closes stdin, including after an unclean Windows exit."""
    try:
        while os.read(sys.stdin.fileno(), 1):
            pass
    except OSError:
        pass
    server.should_exit = True


def run(args) -> int:
    try:
        import uvicorn

        from misaka.serve.app import ServeConfig, create_app
    except ModuleNotFoundError as exc:
        if exc.name not in {"starlette", "uvicorn"}:
            raise
        print("Install misaka[serve] to run the local service.", file=sys.stderr)
        return 2

    if not 0 <= args.port <= 65535 or args.host != "127.0.0.1":
        print("Use 127.0.0.1 with a port between 0 and 65535.", file=sys.stderr)
        return 2
    if args.desktop and (not _control_pipe(sys.stdin) or not _control_pipe(sys.stdout)):
        print("Desktop mode requires private input and output pipes.", file=sys.stderr)
        return 2

    from misaka.cli import bootstrap

    bootstrap.install(check_settings=False)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            # Retain the bound socket up to and including Uvicorn startup.
            sock.bind((args.host, args.port))
            config = ServeConfig(
                host=args.host,
                port=sock.getsockname()[1],
                ui_dir=Path(args.ui_dir) if args.ui_dir else None,
            )
            app = create_app(config)
        except (OSError, ValueError, RuntimeError):
            print(
                "Cannot start the service. Check port, UI directory and profile permissions.",
                file=sys.stderr,
            )
            return 1

        class LocalServer(uvicorn.Server):
            async def startup(self, sockets=None):
                await super().startup(sockets=sockets)
                if not self.started:
                    return
                state = app.state
                code = state.auth.issue_code(desktop=args.desktop)
                if args.desktop:
                    ready = {
                        "origin": state.origin,
                        "serverInstanceId": state.server_instance_id,
                        "pairCode": code,
                        "managerToken": state.auth.issue_manager(),
                    }
                    print(json.dumps(ready), flush=True)
                    threading.Thread(
                        target=_watch_parent, args=(self,), daemon=True
                    ).start()
                else:
                    print(
                        f"Open {state.origin}\nPairing code (valid for 2 minutes): {code}",
                        flush=True,
                    )

            async def shutdown(self, sockets=None):
                app.state.events.close()
                await super().shutdown(sockets=sockets)

        server = LocalServer(
            uvicorn.Config(
                app,
                host=config.host,
                port=config.port,
                workers=1,
                proxy_headers=False,
                access_log=False,
                server_header=False,
                log_level="warning",
                ws="none",
                timeout_graceful_shutdown=5,
            )
        )
        try:
            server.run(sockets=[sock])
        except KeyboardInterrupt:
            # Uvicorn re-raises the signal after graceful shutdown.
            return 130
        return 0 if server.started else 1
