"""An unreachable device fails fast: short connect timeout, few retries, cool-down."""

import asyncio
import os
import sys
import types

import httpx
import pytest
import requests
from requests.adapters import HTTPAdapter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import main  # noqa: E402
from middleware import auth as auth_middleware  # noqa: E402
from routes import deco as deco_routes  # noqa: E402
from routes import settings as settings_routes  # noqa: E402
from services import availability  # noqa: E402
from services.chester_client import ChesterAPIError, ChesterClient  # noqa: E402
from services.deco_client import DecoClient  # noqa: E402
from services.deco_service import DecoService  # noqa: E402
from services.hiboost_client import HiBoostClient  # noqa: E402

URL = "http://192.0.2.10/api"  # documentation address, never contacted


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock(monkeypatch):
    fake = Clock()
    monkeypatch.setattr(availability, "clock", fake)
    return fake


@pytest.fixture
def network(monkeypatch):
    """Replace the socket layer: record the timeout of every attempt, then fail or answer."""
    state = types.SimpleNamespace(
        timeouts=[], fail=True, error=requests.exceptions.ConnectTimeout
    )

    def send(adapter, request, **kwargs):
        state.timeouts.append(kwargs.get("timeout"))
        if state.fail:
            raise state.error("no answer")
        response = requests.Response()
        response.status_code = 200
        response.request = request
        response.url = request.url
        response._content = b"{}"
        return response

    monkeypatch.setattr(HTTPAdapter, "send", send)
    return state


def _fail(session, times):
    for _ in range(times):
        with pytest.raises(requests.exceptions.ConnectionError):
            session.post(URL, timeout=10)


@pytest.mark.parametrize(
    "make_session",
    [
        lambda: DecoClient(use_cloud=False, verify_ssl=False)._http_session,
        lambda: ChesterClient()._session,
        lambda: HiBoostClient()._session,
    ],
    ids=["deco", "chester", "hiboost"],
)
def test_repeated_failures_stop_reaching_the_device(network, clock, make_session):
    session = make_session()
    _fail(session, 5)
    assert len(network.timeouts) == availability.FAILURE_THRESHOLD
    with pytest.raises(availability.DeviceUnavailableError, match="unavailable"):
        session.post(URL, timeout=10)


def test_connect_timeout_is_short_and_read_timeout_is_kept(network, clock):
    _fail(ChesterClient()._session, 1)
    assert network.timeouts == [(availability.CONNECT_TIMEOUT, 10)]


def test_cool_down_ends_by_itself_with_one_probe(network, clock):
    session = ChesterClient()._session
    _fail(session, 3)
    clock.now += availability.COOL_DOWN_SECONDS + 1
    _fail(session, 3)  # one probe reaches the device, the rest wait again
    assert len(network.timeouts) == availability.FAILURE_THRESHOLD + 1

    clock.now += availability.COOL_DOWN_SECONDS + 1
    network.fail = False
    assert session.post(URL, timeout=10).status_code == 200
    assert session.post(URL, timeout=10).status_code == 200
    assert availability.status(URL) == {"available": True, "retry_after_seconds": 0}


def test_a_success_between_failures_resets_the_count(network, clock):
    session = ChesterClient()._session
    for _ in range(3):
        network.fail = True
        _fail(session, availability.FAILURE_THRESHOLD - 1)
        network.fail = False
        session.post(URL, timeout=10)
    assert availability.status(URL)["available"]


def test_a_slow_device_is_not_treated_as_unreachable(network, clock):
    network.error = requests.exceptions.ReadTimeout
    session = ChesterClient()._session
    for _ in range(4):
        with pytest.raises(requests.exceptions.ReadTimeout):
            session.post(URL, timeout=10)
    assert len(network.timeouts) == 4
    assert availability.status(URL)["available"]


def test_cloud_mode_reports_an_unreachable_router(network, clock, monkeypatch):
    client = DecoClient(local_endpoint="http://192.0.2.10", use_cloud=True)
    monkeypatch.setattr(settings_routes, "deco_client", client)
    monkeypatch.setattr(deco_routes, "deco_service", DecoService(deco_client=client))
    assert settings_routes.get_deco_status()["available"] is True
    _fail(client._http_session, availability.FAILURE_THRESHOLD)
    assert settings_routes.get_deco_status()["available"] is False
    request = types.SimpleNamespace(url=types.SimpleNamespace(path="/api/deco/nodes"))
    answer = asyncio.run(
        main.report_unavailable_integration(request, main.StarletteHTTPException(500))
    )
    assert answer.status_code == 503


def test_cool_down_is_per_host(network, clock):
    _fail(ChesterClient()._session, 3)
    assert not availability.status(URL)["available"]
    assert availability.status("http://192.0.2.11/")["available"]


def test_deco_does_not_retry_a_connection_failure():
    retry = (
        DecoClient(use_cloud=False, verify_ssl=False)
        ._http_session.get_adapter(URL)
        .max_retries
    )
    assert retry.connect == 0 and retry.read is False and retry.total <= 1
    assert (
        not retry.respect_retry_after_header
    )  # the router must not choose how long we sleep


def test_unreachable_ssh_is_tried_twice_then_skipped(monkeypatch, clock):
    import paramiko

    attempts = []

    def connect(self, **kwargs):
        attempts.append(kwargs["timeout"])
        raise OSError("no route to host")

    monkeypatch.setattr(paramiko.SSHClient, "connect", connect)
    client = ChesterClient(host="192.0.2.10", password="x")
    for _ in range(4):
        with pytest.raises(ChesterAPIError):
            client.ssh_exec("true")
    assert (
        attempts == [availability.SSH_CONNECT_TIMEOUT] * availability.FAILURE_THRESHOLD
    )


def test_api_reports_the_integration_as_unavailable(network, clock, monkeypatch):
    monkeypatch.setattr(auth_middleware, "HOMESENTINEL_API_KEY", "")
    client = DecoClient(
        local_endpoint="http://192.0.2.10", use_cloud=False, verify_ssl=False
    )
    client.username, client.password = "admin", "x"
    monkeypatch.setattr(deco_routes, "deco_service", DecoService(deco_client=client))
    monkeypatch.setattr(settings_routes, "deco_client", client)

    async def requests_made():
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as api:
            for _ in range(2):
                await api.get("/api/deco/wifi-config")
            return await api.get("/api/deco/wifi-config"), await api.get(
                "/api/settings/deco/status"
            )

    data, status = asyncio.run(requests_made())
    assert data.status_code == 503
    assert data.json()["detail"] == "Deco is unavailable"
    assert int(data.headers["Retry-After"]) > 0
    assert status.json()["available"] is False
    assert status.json()["retry_after_seconds"] > 0


def test_reset_ends_the_cool_down(network, clock):
    _fail(ChesterClient()._session, 3)
    availability.reset()
    assert availability.status(URL)["available"]
