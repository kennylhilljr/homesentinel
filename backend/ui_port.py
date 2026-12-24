"""Serve the app on a second, loopback-only plain HTTP port for the local dashboard."""

import asyncio
import contextlib
import logging
import signal
import socket

import uvicorn

logger = logging.getLogger(__name__)

RETRY_SECONDS = 1


class _Server(uvicorn.Server):
    """A server that leaves signals to serve_with_ui_port, which stops two of them."""

    @contextlib.contextmanager
    def capture_signals(self):
        yield


def _bind(port: int) -> socket.socket:
    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(("127.0.0.1", port))
    except OSError:
        sock.close()
        raise
    return sock


async def _wait_for_port(port: int, stopped) -> socket.socket | None:
    """Bind the dashboard port on loopback, or return None once `stopped()` is true.

    Another program may hold the port when the backend starts and free it later.
    """
    reported = False
    while not stopped():
        try:
            sock = _bind(port)
        except OSError as error:
            if not reported:
                logger.error(
                    "Dashboard port %s is not available, will keep trying: %s",
                    port,
                    error,
                )
                reported = True
            await asyncio.sleep(RETRY_SECONDS)
        else:
            if reported:
                logger.info("Dashboard port %s is available now", port)
            return sock
    return None


def serve_with_ui_port(app, options: dict, port: int) -> None:
    """Run the main server as configured, plus plain HTTP on `port`, until a signal.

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
        if primary.started:
            sock = await _wait_for_port(
                port, lambda: side.should_exit or main_task.done()
            )
            if sock is not None:
                with sock:
                    await side.serve(sockets=[sock])  # returns once asked to stop
        primary.should_exit = True
        await main_task

    previous = {
        sig: signal.signal(sig, stop) for sig in (signal.SIGINT, signal.SIGTERM)
    }
    try:
        asyncio.run(run())
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    if not primary.started and not side.should_exit:
        raise SystemExit(3)  # as uvicorn.run does when startup fails
