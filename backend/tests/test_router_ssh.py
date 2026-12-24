"""The router password must not leave unless the router's host key is pinned.

A real paramiko server on a socket pair stands in for the router and records
every password it is offered. No network is used.
"""

import socket
import threading
from unittest import mock

import paramiko
import pytest

from services import availability
from services.chester_client import ChesterAPIError, ChesterClient
from services.speedtest_service import SpeedTestService

HOST = "192.0.2.1"
PASSWORD = "test-password"
ROUTER_KEY = paramiko.RSAKey.generate(2048)
OTHER_KEY = paramiko.RSAKey.generate(2048)


class _Router(paramiko.ServerInterface):
    def __init__(self, offered):
        self.offered = offered

    def get_allowed_auths(self, username):
        return "password"

    def check_auth_password(self, username, password):
        self.offered.append(password)
        return paramiko.AUTH_FAILED


@pytest.fixture
def router(monkeypatch, tmp_path):
    """Returns (passwords offered to the router, path of the known_hosts file)."""
    offered, transports = [], []
    known_hosts = tmp_path / "known_hosts"
    monkeypatch.setenv("CHESTER_SSH_HOST", HOST)
    monkeypatch.setenv("CHESTER_SSH_PORT", "22")
    monkeypatch.setenv("CHESTER_SSH_PASSWORD", PASSWORD)
    monkeypatch.setenv("CHESTER_SSH_KEY", str(tmp_path / "no-key"))
    monkeypatch.setenv("CHESTER_SSH_KNOWN_HOSTS", str(known_hosts))
    real_connect = paramiko.SSHClient.connect

    def connect(client, **kwargs):
        ours, theirs = socket.socketpair()

        def serve():
            transport = paramiko.Transport(theirs)
            transports.append(transport)
            transport.add_server_key(ROUTER_KEY)
            try:
                transport.start_server(server=_Router(offered))
            except (paramiko.SSHException, EOFError, OSError):
                pass  # the client hung up during negotiation

        threading.Thread(target=serve, daemon=True).start()
        return real_connect(client, sock=ours, **kwargs)

    monkeypatch.setattr(paramiko.SSHClient, "connect", connect)
    availability.reset()
    yield offered, known_hosts
    for transport in transports:
        transport.close()
    availability.reset()


def _pin(known_hosts, key):
    known_hosts.write_text(f"{HOST} {key.get_name()} {key.get_base64()}\n")


def _scan():
    with pytest.raises(ChesterAPIError) as error:
        ChesterClient(host=HOST).ssh_exec("true")
    return str(error.value)


def _static_lease():
    result = ChesterClient(host=HOST)._ssh_static_lease(
        "aa:bb:cc:00:00:01", "192.0.2.20", "printer", True
    )
    assert result["success"] is False
    return result["detail"]


def _speedtest():
    service = SpeedTestService(db=None)
    service._get_cellular_snapshot = lambda: {}
    with (
        mock.patch.object(service, "_store_result"),
        mock.patch.object(
            service, "_store_error_result", lambda test_id, error, cellular: error
        ),
    ):
        return service.run_speedtest()


PATHS = [_scan, _static_lease, _speedtest]


@pytest.mark.parametrize("path", PATHS)
def test_no_pin_refuses_and_names_the_setting(router, path):
    offered, known_hosts = router
    message = path()
    assert offered == []
    assert "CHESTER_SSH_KNOWN_HOSTS" in message
    assert "setup-chester-ssh-key.sh" in message
    assert not known_hosts.exists()  # nothing is trusted on first use


@pytest.mark.parametrize("path", PATHS)
def test_changed_host_key_refuses(router, path):
    offered, known_hosts = router
    _pin(known_hosts, OTHER_KEY)
    path()
    assert offered == []


@pytest.mark.parametrize("path", PATHS)
def test_pinned_router_is_offered_the_password(router, path):
    offered, known_hosts = router
    _pin(known_hosts, ROUTER_KEY)
    path()
    assert offered == [PASSWORD]


def test_static_lease_reads_before_waiting_and_stops_on_a_failed_delete(monkeypatch):
    order = []

    class Stream:
        def __init__(self):
            self.channel = self

        def read(self):
            order.append("read")
            return b""

        def recv_exit_status(self):
            order.append("status")
            return 0

    ssh = mock.MagicMock()
    ssh.exec_command.return_value = (None, Stream(), Stream())
    monkeypatch.setattr("services.router_ssh.connect", lambda *a: (ssh, "key"))
    monkeypatch.setenv("CHESTER_SSH_PASSWORD", PASSWORD)

    ChesterClient(host=HOST)._ssh_static_lease(
        "aa:bb:cc:00:00:01", "192.0.2.20", "printer", False
    )

    assert order == ["read", "read", "status"]
    assert "uci delete dhcp.$idx || exit 1" in ssh.exec_command.call_args.args[0]
