"""HIBOOST_ENABLED turns HiBoost routes, scheduler, polling and network calls on or off together."""

from unittest.mock import MagicMock

import pytest
import requests
from fastapi.testclient import TestClient

import main
from routes import hiboost, settings
from tests.startup_harness import started_app

CREDENTIALS = {"account": "someone@example.test", "password": "not-a-real-password"}

HIBOOST_REQUESTS = [
    ("get", "/api/hiboost/status", None),
    ("get", "/api/hiboost/devices", None),
    ("get", "/api/hiboost/devices/1", None),
    ("get", "/api/hiboost/devices/1/rf-params", None),
    ("get", "/api/hiboost/devices/1/bands/LTE700", None),
    ("post", "/api/hiboost/devices/1/mgc", {"band": "LTE700", "mgc_dl": 1}),
    ("post", "/api/hiboost/devices/1/rf-switch", {"band": "LTE700", "enabled": True}),
    ("post", "/api/hiboost/devices/1/refresh", None),
    ("get", "/api/hiboost/history", None),
    ("get", "/api/settings/hiboost/status", None),
    ("post", "/api/settings/hiboost/credentials", CREDENTIALS),
    ("post", "/api/settings/hiboost/test", CREDENTIALS),
]


def _call(method, path, body):
    kwargs = {} if body is None else {"json": body}
    return getattr(TestClient(main.app), method)(path, **kwargs)


@pytest.fixture
def network_calls(monkeypatch):
    calls = []

    def record(*args, **kwargs):
        calls.append(args)
        raise AssertionError("HiBoost made a network call")

    monkeypatch.setattr(requests.Session, "request", record)
    return calls


@pytest.mark.parametrize(
    "value,expected",
    [
        (None, True),
        ("", True),
        ("1", True),
        ("true", True),
        ("0", False),
        ("false", False),
        (" FALSE ", False),
        ("no", False),
        ("off", False),
    ],
)
def test_setting_defaults_to_on(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv("HIBOOST_ENABLED", raising=False)
    else:
        monkeypatch.setenv("HIBOOST_ENABLED", value)
    assert hiboost.hiboost_enabled() is expected


@pytest.mark.parametrize("method,path,body", HIBOOST_REQUESTS)
def test_off_hides_every_hiboost_route_and_makes_no_call(
    monkeypatch, network_calls, method, path, body
):
    monkeypatch.setenv("HIBOOST_ENABLED", "false")
    client = MagicMock()
    monkeypatch.setattr(hiboost, "hiboost_client", client)
    monkeypatch.setattr(hiboost, "hiboost_service", client)
    monkeypatch.setattr(settings, "hiboost_client", client)

    response = _call(method, path, body)

    assert response.status_code == 404
    assert client.mock_calls == []
    assert network_calls == []


def test_on_serves_hiboost_routes(monkeypatch):
    monkeypatch.delenv("HIBOOST_ENABLED", raising=False)
    service = MagicMock()
    service.get_device_list.return_value = [{"id": 1}]
    monkeypatch.setattr(hiboost, "hiboost_service", service)
    monkeypatch.setattr(settings, "hiboost_client", None)

    assert _call("get", "/api/hiboost/devices", None).json() == {
        "devices": [{"id": 1}],
        "total": 1,
    }
    assert _call("get", "/api/settings/hiboost/status", None).status_code == 200


def test_off_at_startup_builds_no_client_scheduler_or_credentials(
    monkeypatch, network_calls, tmp_path
):
    monkeypatch.setenv("HIBOOST_ENABLED", "false")
    loader = MagicMock()
    monkeypatch.setattr(settings, "load_hiboost_credentials_on_startup", loader)

    with started_app(monkeypatch, tmp_path / "off.db") as fakes:
        assert main.hiboost_client_instance is None
        assert main.hiboost_scheduler is None
        assert hiboost.hiboost_service is None

    fakes["hiboost_client_class"].assert_not_called()
    fakes["hiboost_scheduler_class"].assert_not_called()
    loader.assert_not_called()
    assert network_calls == []


def test_on_at_startup_starts_and_stops_the_scheduler(monkeypatch, tmp_path):
    monkeypatch.delenv("HIBOOST_ENABLED", raising=False)

    with started_app(monkeypatch, tmp_path / "on.db") as fakes:
        scheduler = fakes["hiboost_scheduler_class"].return_value
        scheduler.start.assert_awaited_once()

    fakes["hiboost_client_class"].assert_called_once()
    scheduler.stop.assert_awaited_once()


@pytest.mark.parametrize("value,expected", [("false", False), ("true", True)])
def test_dashboard_config_reports_the_setting(monkeypatch, value, expected):
    monkeypatch.setenv("HIBOOST_ENABLED", value)
    device_service, polling_manager = MagicMock(), MagicMock()
    device_service.get_polling_config.return_value = {}
    polling_manager.get_status.return_value = {}
    monkeypatch.setattr(main, "device_service", device_service)
    monkeypatch.setattr(main, "polling_manager", polling_manager)

    assert (
        _call("get", "/api/config/polling", None).json()["hiboost_enabled"] is expected
    )
