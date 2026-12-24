"""Tests for main.run_server(): the startup policy is applied before uvicorn starts."""

import http.client
import logging
import os
import signal
import socket
import subprocess
import sys
import time

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import main  # noqa: E402
from middleware import auth as auth_middleware  # noqa: E402

KEY = "s3cr3t-key-value"
POLICY_VARS = (
    "HOMESENTINEL_HOST",
    "HOMESENTINEL_API_KEY",
    "HOMESENTINEL_ALLOW_INSECURE_BIND",
    "BACKEND_PORT",
    "HOMESENTINEL_UI_PORT",
)


@pytest.fixture
def calls(monkeypatch):
    """Record uvicorn.run calls and start every test from a clean policy environment."""
    for name in POLICY_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(auth_middleware, "HOMESENTINEL_API_KEY", "")
    recorded = []
    monkeypatch.setattr(
        main.uvicorn, "run", lambda *args, **kwargs: recorded.append((args, kwargs))
    )
    sigterm_handler = signal.getsignal(signal.SIGTERM)
    yield recorded
    signal.signal(signal.SIGTERM, sigterm_handler)


def _enforced_key(monkeypatch, key):
    """Set the key both in the environment and in the middleware that enforces it."""
    monkeypatch.setenv("HOMESENTINEL_API_KEY", key)
    monkeypatch.setattr(auth_middleware, "HOMESENTINEL_API_KEY", key)


def _write_certs(path):
    (path / "cert.pem").write_text("cert")
    (path / "key.pem").write_text("key")


def test_default_binds_localhost_without_tls(tmp_path, calls):
    main.run_server(cert_dir=str(tmp_path))
    assert len(calls) == 1
    kwargs = calls[0][1]
    assert kwargs["host"] == "127.0.0.1"
    assert kwargs["port"] == 8443
    assert kwargs["ssl_certfile"] is None
    assert kwargs["ssl_keyfile"] is None


def test_default_binds_localhost_with_tls(tmp_path, calls):
    _write_certs(tmp_path)
    main.run_server(cert_dir=str(tmp_path))
    kwargs = calls[0][1]
    assert kwargs["host"] == "127.0.0.1"
    assert kwargs["ssl_certfile"] == str(tmp_path / "cert.pem")
    assert kwargs["ssl_keyfile"] == str(tmp_path / "key.pem")


def test_non_loopback_without_key_exits(tmp_path, calls, monkeypatch):
    _write_certs(tmp_path)
    monkeypatch.setenv("HOMESENTINEL_HOST", "0.0.0.0")
    with pytest.raises(SystemExit) as exc:
        main.run_server(cert_dir=str(tmp_path))
    assert exc.value.code == 1
    assert calls == []


def test_non_loopback_without_certs_exits(tmp_path, calls, monkeypatch):
    monkeypatch.setenv("HOMESENTINEL_HOST", "0.0.0.0")
    _enforced_key(monkeypatch, "k")
    with pytest.raises(SystemExit) as exc:
        main.run_server(cert_dir=str(tmp_path))
    assert exc.value.code == 1
    assert calls == []


def test_env_key_not_enforced_by_middleware_is_refused(tmp_path, calls, monkeypatch):
    """A key that appeared in the env after the middleware loaded does not count as auth."""
    _write_certs(tmp_path)
    monkeypatch.setenv("HOMESENTINEL_HOST", "0.0.0.0")
    monkeypatch.setenv("HOMESENTINEL_API_KEY", KEY)
    with pytest.raises(SystemExit):
        main.run_server(cert_dir=str(tmp_path))
    assert calls == []


def test_non_loopback_with_key_and_certs_starts_without_logging_key(
    tmp_path, calls, caplog, monkeypatch
):
    _write_certs(tmp_path)
    monkeypatch.setenv("HOMESENTINEL_HOST", "0.0.0.0")
    _enforced_key(monkeypatch, KEY)
    with caplog.at_level(logging.INFO):
        main.run_server(cert_dir=str(tmp_path))
    assert calls[0][1]["host"] == "0.0.0.0"
    assert calls[0][1]["ssl_certfile"] == str(tmp_path / "cert.pem")
    assert "bind=0.0.0.0:8443 (non-loopback) tls=on auth=on" in caplog.text
    assert KEY not in caplog.text

    # The app that was started actually enforces the key the policy saw.
    client = TestClient(calls[0][0][0])
    assert client.get("/api/devices").status_code == 401
    assert client.get("/api/devices", headers={"X-API-Key": "wrong"}).status_code == 401
    # The configured key gets past auth (the catch-all then answers 404 for an unknown API path).
    assert (
        client.get("/api/no-such-route", headers={"X-API-Key": KEY}).status_code == 404
    )


def test_insecure_override_starts_and_warns(tmp_path, calls, caplog, monkeypatch):
    monkeypatch.setenv("HOMESENTINEL_HOST", "0.0.0.0")
    monkeypatch.setenv("HOMESENTINEL_ALLOW_INSECURE_BIND", "1")
    with caplog.at_level(logging.INFO):
        main.run_server(cert_dir=str(tmp_path))
    assert calls[0][1]["host"] == "0.0.0.0"
    assert calls[0][1]["ssl_certfile"] is None
    assert "HOMESENTINEL_ALLOW_INSECURE_BIND" in caplog.text


STUB_SERVER = """
import sys
import main

async def app(scope, receive, send):
    if scope["type"] == "http":
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

main.app = app  # no scanners or database, only the real run_server()
main.run_server(cert_dir=sys.argv[1])
"""


def _start_server(source, *args, env_extra=None):
    """Start `python -c source *args` from the backend dir on a free port; return (proc, port)."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {k: v for k, v in os.environ.items() if k not in POLICY_VARS}
    env["BACKEND_PORT"] = str(port)
    env.update(env_extra or {})
    backend_dir = os.path.dirname(os.path.abspath(main.__file__))
    proc = subprocess.Popen(
        [sys.executable, "-c", source, *args], cwd=backend_dir, env=env
    )
    return proc, port


def _wait_until_listening(proc, port):
    deadline = time.monotonic() + 60
    while True:
        assert proc.poll() is None, "server exited before it was listening"
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
            return
        except OSError:
            assert time.monotonic() < deadline, "server never started listening"
            time.sleep(0.1)


def test_sigterm_exits_zero(tmp_path):
    proc, port = _start_server(STUB_SERVER, str(tmp_path))
    try:
        _wait_until_listening(proc, port)
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=30) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


SSE_SERVER = """
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI

import main
from middleware.auth import APIKeyAuthMiddleware
from routes import sse


@asynccontextmanager
async def lifespan(app):
    yield
    Path(sys.argv[2]).write_text("ran")


app = FastAPI(lifespan=lifespan)
app.add_middleware(APIKeyAuthMiddleware)
app.include_router(sse.router)
main.app = app  # no scanners or database, only the real run_server() and the real SSE route
main.run_server(cert_dir=sys.argv[1])
"""


def test_sigterm_with_open_sse_stream_runs_shutdown_hook_and_exits_zero(tmp_path):
    """An open dashboard must not keep the backend from stopping (issue #89)."""
    marker = tmp_path / "shutdown-ran"
    proc, port = _start_server(SSE_SERVER, str(tmp_path), str(marker))
    conn = None
    try:
        _wait_until_listening(proc, port)
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.request("GET", "/api/sse/events")
        response = conn.getresponse()
        assert response.status == 200
        assert response.readline() == b"event: connected\n"  # the stream is open
        assert not marker.exists()
        proc.send_signal(signal.SIGTERM)
        # Keep the stream open until the process has exited: closing it first would hide the bug.
        assert proc.wait(timeout=15) == 0
        assert marker.read_text() == "ran"
    finally:
        if conn is not None:
            conn.close()
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _get_status(port, path="/"):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request("GET", path)
        return conn.getresponse().status
    finally:
        conn.close()


def test_ui_port_serves_the_same_app_over_plain_http(tmp_path):
    ui_port = _free_port()
    proc, port = _start_server(
        STUB_SERVER, str(tmp_path), env_extra={"HOMESENTINEL_UI_PORT": str(ui_port)}
    )
    try:
        _wait_until_listening(proc, port)
        _wait_until_listening(proc, ui_port)
        assert _get_status(port) == 200
        assert _get_status(ui_port) == 200
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=30) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_sigterm_with_a_stream_open_on_the_ui_port_still_exits_zero(tmp_path):
    marker = tmp_path / "shutdown-ran"
    ui_port = _free_port()
    proc, port = _start_server(
        SSE_SERVER,
        str(tmp_path),
        str(marker),
        env_extra={"HOMESENTINEL_UI_PORT": str(ui_port)},
    )
    conn = None
    try:
        _wait_until_listening(proc, port)
        _wait_until_listening(proc, ui_port)
        conn = http.client.HTTPConnection("127.0.0.1", ui_port, timeout=10)
        conn.request("GET", "/api/sse/events")
        response = conn.getresponse()
        assert response.readline() == b"event: connected\n"
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=15) == 0
        assert marker.read_text() == "ran"
    finally:
        if conn is not None:
            conn.close()
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_busy_ui_port_does_not_stop_the_backend(tmp_path):
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        ui_port = taken.getsockname()[1]
        proc, port = _start_server(
            STUB_SERVER, str(tmp_path), env_extra={"HOMESENTINEL_UI_PORT": str(ui_port)}
        )
        try:
            _wait_until_listening(proc, port)
            assert _get_status(port) == 200
            proc.send_signal(signal.SIGTERM)
            assert proc.wait(timeout=30) == 0
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def test_ui_port_is_used_once_it_is_free(tmp_path):
    """The program that held the port during startup may stop later."""
    taken = socket.socket()
    taken.bind(("127.0.0.1", 0))
    taken.listen()
    ui_port = taken.getsockname()[1]
    proc, port = _start_server(
        STUB_SERVER, str(tmp_path), env_extra={"HOMESENTINEL_UI_PORT": str(ui_port)}
    )
    try:
        _wait_until_listening(proc, port)
        assert _get_status(port) == 200
        taken.close()
        _wait_until_listening(proc, ui_port)
        assert _get_status(ui_port) == 200
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=30) == 0
    finally:
        taken.close()
        if proc.poll() is None:
            proc.kill()
            proc.wait()
