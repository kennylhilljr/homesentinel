"""Serve the app on a second, loopback-only plain HTTP port for the local dashboard."""

import asyncio
import contextlib
import logging
import signal
import socket

import uvicorn

logger = logging.getLogger(__name__)


class _Server(uvicorn.Server):
    """A server that leaves signals to serve_with_ui_port, which stops two of them."""

    @contextlib.contextmanager
    def capture_signals(self):
        yield


def bind_ui_socket(port: int) -> socket.socket | None:
    """Bind the dashboard port on loopback, or return None if it is taken."""
    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(("127.0.0.1", port))
    except OSError as error:
        sock.close()
        logger.error("Dashboard port %s is not available: %s", port, error)
        return None
    return sock


def serve_with_ui_port(app, options: dict, sock: socket.socket) -> None:
    """Run the main server as configured, plus plain HTTP on `sock`, until a signal.

    Startup and shutdown hooks run once, on the main server. The dashboard server
    stops first so that the shutdown hook runs after its requests have finished.
    """
    primary = _Server(uvicorn.Config(app, **options))
    side = _Server(
        uvicorn.Config(
            app,
            lifespan="off",
            log_level=options.get("log_level"),
            timeout_graceful_shutdown=options.get("timeout_graceful_shutdown"),
        )
    )

    def stop(signum, frame):
        side.should_exit = True
        if not primary.started:
            primary.should_exit = True

    async def run() -> None:
        main_task = asyncio.create_task(primary.serve())
        while not (primary.started or main_task.done()):
            await asyncio.sleep(0.05)
        if primary.started and not side.should_exit:
            await side.serve(sockets=[sock])  # returns once asked to stop
        primary.should_exit = True
        await main_task

    previous = {
        sig: signal.signal(sig, stop) for sig in (signal.SIGINT, signal.SIGTERM)
    }
    try:
        asyncio.run(run())
    finally:
        sock.close()
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    if not primary.started and not side.should_exit:
        raise SystemExit(3)  # as uvicorn.run does when startup fails
