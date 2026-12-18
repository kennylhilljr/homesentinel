"""
Tests for WiFi configuration reads and updates against the real Deco
admin/wireless?form=wlan read shape (tests/fixtures/deco_wlan_read.json, a
redacted capture: SSIDs are base64 of placeholder text, passwords "REDACTED").

No test talks to a router: DecoClient's HTTP layer (_local_encrypted_request)
is mocked and every write payload is asserted exactly.
"""

import base64
import copy
import json
import os
import sys
import threading
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import routes.deco as deco_routes  # noqa: E402
import services.deco_client as deco_client_module  # noqa: E402
from routes.deco import router  # noqa: E402
from services.deco_client import APIConnectionError, DecoClient  # noqa: E402
from services.deco_service import (  # noqa: E402
    BAND_STEERING_UNSUPPORTED_MESSAGE,
    WIFI_UPDATE_UNSUPPORTED_MESSAGE,
    DecoService,
    WiFiConfigValidationError,
    WiFiUpdateNotSupportedError,
)

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "deco_wlan_read.json").read_text())
WLAN_PATH = "admin/wireless?form=wlan"
READ_BODY = json.dumps({"operation": "read"})


def b64(text):
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


class RecordingLock:
    """Stands in for _local_api_lock and logs every acquire and release into events."""

    def __init__(self, events):
        self._lock = threading.Lock()
        self._events = events

    def __enter__(self):
        self._lock.acquire()
        self._events.append("acquire")
        return self

    def __exit__(self, *exc):
        self._events.append("release")
        self._lock.release()
        return False

    def locked(self):
        return self._lock.locked()


def local_client(read_result=None):
    """A local-mode DecoClient whose router I/O is a mock returning read_result for reads.

    client.events logs router requests ("read"/"write") and, when record_lock
    is used, lock acquire/release in order.
    """
    client = DecoClient(use_cloud=False)
    read_result = copy.deepcopy(FIXTURE if read_result is None else read_result)

    def fake_request(path, data):
        assert path == WLAN_PATH
        operation = json.loads(data)["operation"]
        client.events.append(operation)
        return read_result if operation == "read" else {}

    client.events = []
    client._local_encrypted_request = Mock(side_effect=fake_request)
    return client


@pytest.fixture
def record_lock(monkeypatch):
    """Swap in a RecordingLock; returns a function that binds it to a client's events."""

    def bind(client):
        lock = RecordingLock(client.events)
        monkeypatch.setattr(deco_client_module, "_local_api_lock", lock)
        return lock

    return bind


def write_calls(client):
    return [c for c in client._local_encrypted_request.call_args_list if c.args[1] != READ_BODY]


# --- fixture sanity ---------------------------------------------------------


def test_fixture_is_redacted_and_keeps_shape():
    for band in ("band2_4", "band5_1", "band6"):
        assert set(FIXTURE[band]) == {"host", "guest", "backhaul"}
        host = FIXTURE[band]["host"]
        assert host["password"] == "REDACTED"
        assert base64.b64decode(host["ssid"]).decode() == f"REDACTED-SSID-{band}.host"
    for section in ("iot", "mlo"):
        assert FIXTURE[section]["host"]["password"] == "REDACTED"


# --- read side ----------------------------------------------------------------


def test_enrich_parses_nested_host_bands_from_fixture():
    config = DecoService(deco_client=Mock())._enrich_wifi_config(FIXTURE)

    assert config["ssid"] == "REDACTED-SSID-band2_4.host"
    assert config["bands"] == ["2.4 GHz", "5 GHz", "6 GHz"]
    assert config["channel_2_4ghz"] == "3"
    assert config["channel_5ghz"] == "36"
    assert config["channel_6ghz"] == "69"
    assert config["band_steering_enabled"] is False


def test_enrich_lists_only_enabled_and_present_bands():
    raw = copy.deepcopy(FIXTURE)
    raw["band5_1"]["host"]["enable"] = False
    del raw["band6"]
    raw["band2_4"]["host"]["channel"] = 0

    config = DecoService(deco_client=Mock())._enrich_wifi_config(raw)

    assert config["bands"] == ["2.4 GHz"]
    assert config["channel_2_4ghz"] == "Auto"
    assert config["channel_6ghz"] is None


def test_enrich_keeps_flat_shape_fallback():
    config = DecoService(deco_client=Mock())._enrich_wifi_config({"ssid": "HomeNet", "band_steering": True})

    assert config["ssid"] == "HomeNet"
    assert config["band_steering_enabled"] is True


# --- DecoClient.update_wifi_settings -----------------------------------------------


def test_update_writes_ssid_and_password_to_every_host_band(record_lock):
    client = local_client()
    lock = record_lock(client)

    changed = client.update_wifi_settings(ssid="New Net", password="new-pass-123")

    assert changed == ["band2_4", "band5_1", "band6"]
    # One hold of the shared local API lock covers both the read and the write:
    # no release (and so no other local session) can come between them.
    assert client.events == ["acquire", "read", "write", "release"]
    assert not lock.locked()
    host = {"ssid": b64("New Net"), "password": b64("new-pass-123")}
    calls = write_calls(client)
    assert len(calls) == 1
    assert calls[0].args[0] == WLAN_PATH
    assert json.loads(calls[0].args[1]) == {
        "operation": "write",
        "params": {"band2_4": {"host": host}, "band5_1": {"host": host}, "band6": {"host": host}},
    }


def test_update_sends_only_changed_keys_and_bands():
    raw = copy.deepcopy(FIXTURE)
    for band in ("band2_4", "band5_1", "band6"):
        raw[band]["host"]["ssid"] = b64("Home")
    raw["band6"]["host"]["password"] = b64("same-pass-1")
    client = local_client(raw)

    changed = client.update_wifi_settings(ssid="Home", password="same-pass-1")

    assert changed == ["band2_4", "band5_1"]
    payload = json.loads(write_calls(client)[0].args[1])
    assert payload == {
        "operation": "write",
        "params": {
            "band2_4": {"host": {"password": b64("same-pass-1")}},
            "band5_1": {"host": {"password": b64("same-pass-1")}},
        },
    }


def test_update_skips_absent_bands_and_leaves_other_networks_alone():
    raw = copy.deepcopy(FIXTURE)
    del raw["band6"]
    client = local_client(raw)

    changed = client.update_wifi_settings(ssid="New Net")

    assert changed == ["band2_4", "band5_1"]
    params = json.loads(write_calls(client)[0].args[1])["params"]
    assert params == {"band2_4": {"host": {"ssid": b64("New Net")}}, "band5_1": {"host": {"ssid": b64("New Net")}}}


def test_update_without_changes_does_not_write():
    raw = copy.deepcopy(FIXTURE)
    for band in ("band2_4", "band5_1", "band6"):
        raw[band]["host"]["ssid"] = b64("Home")
    client = local_client(raw)

    assert client.update_wifi_settings(ssid="Home") == []
    assert write_calls(client) == []


def test_update_encodes_non_ascii_ssid_as_utf8_base64():
    client = local_client()

    client.update_wifi_settings(ssid="Café ☕")

    params = json.loads(write_calls(client)[0].args[1])["params"]
    assert params["band2_4"]["host"]["ssid"] == b64("Café ☕")


@pytest.mark.parametrize("read_result", [{}, {"is_eg": False, "iot": FIXTURE["iot"]}, {"band2_4": {"guest": {}}}])
def test_update_without_any_host_band_raises_and_does_not_write(read_result):
    client = local_client(read_result)

    with pytest.raises(APIConnectionError, match="no main \\(host\\) band"):
        client.update_wifi_settings(ssid="New Net")
    assert write_calls(client) == []
    assert not deco_client_module._local_api_lock.locked()


def test_update_in_cloud_mode_raises_without_router_call():
    client = DecoClient(use_cloud=True)
    client._local_encrypted_request = Mock()
    client._cloud_request = Mock()

    with pytest.raises(NotImplementedError):
        client.update_wifi_settings(ssid="New Net")
    client._local_encrypted_request.assert_not_called()
    client._cloud_request.assert_not_called()


# --- DecoService.update_wifi_config -------------------------------------------------


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({}, "Provide a new ssid and/or password"),
        ({"band_steering": True}, BAND_STEERING_UNSUPPORTED_MESSAGE),
        ({"ssid": ""}, "SSID must be 1 to 32 bytes"),
        ({"ssid": "x" * 33}, "SSID must be 1 to 32 bytes"),
        ({"ssid": "é" * 17}, "SSID must be 1 to 32 bytes"),
        ({"ssid": 123}, "SSID must be 1 to 32 bytes"),
        ({"password": "short"}, "Password must be 8 to 63 printable ASCII characters"),
        ({"password": "x" * 64}, "Password must be 8 to 63 printable ASCII characters"),
        ({"password": "pässwörd1"}, "Password must be 8 to 63 printable ASCII characters"),
        ({"password": "tab\there1"}, "Password must be 8 to 63 printable ASCII characters"),
    ],
)
def test_service_rejects_invalid_input_without_router_call(kwargs, message):
    mock_client = Mock()
    service = DecoService(deco_client=mock_client)
    mock_client.reset_mock()

    with pytest.raises(WiFiConfigValidationError) as exc_info:
        service.update_wifi_config(**kwargs)

    assert str(exc_info.value) == message
    assert mock_client.mock_calls == []


def test_service_update_calls_client_and_clears_cache():
    mock_client = Mock()
    mock_client.update_wifi_settings.return_value = ["band2_4", "band5_1"]
    service = DecoService(deco_client=mock_client)
    service._wifi_config_cache = {"ssid": "Old"}

    result = service.update_wifi_config(ssid="x" * 32, password="p" * 63)

    assert result == {"changed_bands": ["band2_4", "band5_1"]}
    mock_client.update_wifi_settings.assert_called_once_with(ssid="x" * 32, password="p" * 63)
    assert service._wifi_config_cache is None


def test_service_update_clears_cache_when_write_fails():
    mock_client = Mock()
    mock_client.update_wifi_settings.side_effect = APIConnectionError("timeout")
    service = DecoService(deco_client=mock_client)
    service._wifi_config_cache = {"ssid": "Old"}

    with pytest.raises(APIConnectionError):
        service.update_wifi_config(password="new-pass-123")
    assert service._wifi_config_cache is None


def test_service_update_maps_cloud_mode_to_not_supported():
    mock_client = Mock()
    mock_client.update_wifi_settings.side_effect = NotImplementedError("cloud")
    service = DecoService(deco_client=mock_client)

    with pytest.raises(WiFiUpdateNotSupportedError) as exc_info:
        service.update_wifi_config(ssid="New Net")
    assert str(exc_info.value) == WIFI_UPDATE_UNSUPPORTED_MESSAGE


# --- PUT /api/deco/wifi-config ---------------------------------------------------------


@pytest.fixture
def api_client():
    app = FastAPI()
    app.include_router(router)
    original = deco_routes.deco_service
    yield TestClient(app)
    deco_routes.deco_service = original


def test_put_writes_ssid_and_password_and_returns_updated_config(api_client):
    client = local_client()
    deco_routes.deco_service = DecoService(deco_client=client)

    response = api_client.put("/api/deco/wifi-config", json={"ssid": "New Net", "password": "new-pass-123"})

    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    assert body["changed_bands"] == ["band2_4", "band5_1", "band6"]
    assert body["updated_config"]["bands"] == ["2.4 GHz", "5 GHz", "6 GHz"]
    assert "raw_data" not in body["updated_config"]
    assert "new-pass-123" not in response.text and b64("new-pass-123") not in response.text
    host = {"ssid": b64("New Net"), "password": b64("new-pass-123")}
    assert [json.loads(c.args[1]) for c in write_calls(client)] == [
        {"operation": "write", "params": {"band2_4": {"host": host}, "band5_1": {"host": host}, "band6": {"host": host}}}
    ]


def test_put_succeeds_when_reread_fails(api_client):
    mock_client = Mock()
    mock_client.update_wifi_settings.return_value = ["band2_4"]
    mock_client.get_wifi_settings.side_effect = APIConnectionError("reconnecting")
    deco_routes.deco_service = DecoService(deco_client=mock_client)

    response = api_client.put("/api/deco/wifi-config", json={"ssid": "New Net"})

    assert response.status_code == 200
    assert response.json() == {"success": True, "changed_bands": ["band2_4"], "updated_config": None}


@pytest.mark.parametrize(
    "kwargs, detail",
    [
        ({"json": {"band_steering": True}}, BAND_STEERING_UNSUPPORTED_MESSAGE),
        ({"json": {"ssid": "New Net", "band_steering": False}}, BAND_STEERING_UNSUPPORTED_MESSAGE),
        ({"json": {}}, "Provide a new ssid and/or password"),
        ({"json": {"ssid": None, "password": None}}, "Provide a new ssid and/or password"),
        ({"json": {"password": "short"}}, "Password must be 8 to 63 printable ASCII characters"),
        ({"json": ["band_steering"]}, "Request body must be a JSON object"),
        ({}, "Request body must be a JSON object"),
        ({"content": "not json", "headers": {"Content-Type": "application/json"}}, "Request body must be a JSON object"),
    ],
)
def test_put_rejects_bad_requests_with_400_without_router_call(api_client, kwargs, detail):
    mock_client = Mock()
    deco_routes.deco_service = DecoService(deco_client=mock_client)
    mock_client.reset_mock()

    response = api_client.put("/api/deco/wifi-config", **kwargs)

    assert response.status_code == 400
    assert response.json() == {"detail": detail}
    assert mock_client.mock_calls == []


def test_put_returns_501_in_cloud_mode(api_client):
    client = DecoClient(use_cloud=True)
    client._cloud_request = Mock()
    deco_routes.deco_service = DecoService(deco_client=client)

    response = api_client.put("/api/deco/wifi-config", json={"ssid": "New Net"})

    assert response.status_code == 501
    assert response.json() == {"detail": WIFI_UPDATE_UNSUPPORTED_MESSAGE}
    client._cloud_request.assert_not_called()


def test_put_returns_502_when_router_write_fails(api_client):
    mock_client = Mock()
    mock_client.update_wifi_settings.side_effect = APIConnectionError("Local API error: -40401")
    deco_routes.deco_service = DecoService(deco_client=mock_client)

    response = api_client.put("/api/deco/wifi-config", json={"password": "new-pass-123"})

    assert response.status_code == 502
    assert "new-pass-123" not in response.text


def test_put_returns_500_when_service_not_initialized(api_client):
    deco_routes.deco_service = None

    response = api_client.put("/api/deco/wifi-config", json={"ssid": "New Net"})

    assert response.status_code == 500


def test_get_wifi_config_reads_fixture_shape(api_client):
    deco_routes.deco_service = DecoService(deco_client=local_client())

    response = api_client.get("/api/deco/wifi-config")

    assert response.status_code == 200
    body = response.json()
    assert body["ssid"] == "REDACTED-SSID-band2_4.host"
    assert body["bands"] == ["2.4 GHz", "5 GHz", "6 GHz"]
    assert body["band_steering_enabled"] is False
    assert "REDACTED" not in json.dumps({k: v for k, v in body.items() if k != "ssid"})
