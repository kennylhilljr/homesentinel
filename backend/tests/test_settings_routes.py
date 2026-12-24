"""Saving, loading and testing integration credentials over HTTP."""

import socket
from unittest.mock import AsyncMock, MagicMock

import pytest
import requests
from fastapi.testclient import TestClient

import main
from db import Database
from routes import alarm_com as alarm_routes
from routes import settings as settings_routes
from services.alarm_com_client import AlarmComClient
from services.deco_client import (
    APIConnectionError,
    DecoClient,
    InvalidCredentialsError,
)
from utils import load_encrypted_setting, store_encrypted_setting

LOGIN = {"username": "owner@example.com", "password": "not-a-real-password"}


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr("middleware.auth.HOMESENTINEL_API_KEY", "")
    for name in ("USERNAME", "PASSWORD", "MODE", "LOCAL_ENDPOINT"):
        monkeypatch.delenv(f"DECO_{name}", raising=False)
    database = Database(str(tmp_path / "test.db"))
    database.run_migrations()
    monkeypatch.setattr(settings_routes, "db", database)
    monkeypatch.setattr(settings_routes, "deco_client", DecoClient())
    yield database
    database.close()


@pytest.fixture
def client(db):
    return TestClient(main.app)


def _restart(monkeypatch):
    fresh = DecoClient()
    monkeypatch.setattr(settings_routes, "deco_client", fresh)
    settings_routes.load_deco_credentials_on_startup()
    return fresh


def test_local_mode_without_an_address_survives_a_restart(client, monkeypatch):
    saved = client.post(
        "/api/settings/deco/credentials",
        json={**LOGIN, "mode": "local", "local_endpoint": None},
    )
    assert saved.status_code == 200
    deco = _restart(monkeypatch)
    assert deco.use_cloud is False
    # No guessed address: a local login would send the password there.
    assert deco.local_endpoint == ""
    assert deco.active_endpoint == ""


def test_cloud_mode_keeps_the_local_address(db, monkeypatch):
    """Cloud mode still signs in to the router itself for node and topology calls."""
    creds = {**LOGIN, "mode": "cloud", "local_endpoint": "http://192.168.50.1"}
    with db.get_connection() as conn:
        store_encrypted_setting(conn, "deco_credentials", creds)
    deco = _restart(monkeypatch)
    assert deco.use_cloud is True
    assert deco.local_endpoint == "http://192.168.50.1"

    monkeypatch.setenv("DECO_USERNAME", LOGIN["username"])
    monkeypatch.setenv("DECO_PASSWORD", LOGIN["password"])
    monkeypatch.setenv("DECO_LOCAL_ENDPOINT", "http://192.168.60.1")
    assert _restart(monkeypatch).local_endpoint == "http://192.168.60.1"


@pytest.mark.parametrize("mode", ["cloud", "local"])
def test_a_blank_address_falls_back_to_the_environment(client, monkeypatch, mode):
    """Clearing the field also ends the use of the address saved before."""
    monkeypatch.setenv("DECO_LOCAL_ENDPOINT", "http://192.168.60.1")
    for address in ("http://192.168.50.1", None):
        body = {**LOGIN, "mode": mode, "local_endpoint": address}
        client.post("/api/settings/deco/credentials", json=body)
        expected = address or "http://192.168.60.1"
        assert settings_routes.deco_client.local_endpoint == expected
        status = client.get("/api/settings/deco/status").json()
        assert status["local_endpoint"] == expected
        assert _restart(monkeypatch).local_endpoint == expected


@pytest.mark.parametrize("mode", ["cloud", "local"])
def test_a_saved_address_is_kept_when_the_login_is_in_the_environment(
    client, monkeypatch, mode
):
    body = {**LOGIN, "mode": mode, "local_endpoint": "http://192.168.50.1"}
    client.post("/api/settings/deco/credentials", json=body)
    monkeypatch.setenv("DECO_USERNAME", LOGIN["username"])
    monkeypatch.setenv("DECO_PASSWORD", LOGIN["password"])
    monkeypatch.setenv("DECO_MODE", mode)
    assert _restart(monkeypatch).local_endpoint == "http://192.168.50.1"
    monkeypatch.setenv("DECO_LOCAL_ENDPOINT", "http://192.168.60.1")
    assert _restart(monkeypatch).local_endpoint == "http://192.168.60.1"


def test_status_does_not_offer_a_default_address(client):
    assert client.get("/api/settings/deco/status").json()["local_endpoint"] is None


def test_status_shows_the_saved_address(client):
    body = {**LOGIN, "mode": "local", "local_endpoint": "http://192.168.12.188"}
    client.post("/api/settings/deco/credentials", json=body)
    status = client.get("/api/settings/deco/status").json()
    assert status["local_endpoint"] == "http://192.168.12.188"


@pytest.mark.parametrize("read", ["get_client_list_local", "get_topology_local"])
def test_without_an_address_the_password_goes_nowhere(client, monkeypatch, read):
    sent = MagicMock()
    monkeypatch.setattr(requests.Session, "request", sent)
    body = {**LOGIN, "mode": "cloud", "local_endpoint": None}
    client.post("/api/settings/deco/credentials", json=body)
    with pytest.raises(APIConnectionError, match="No Deco local address"):
        getattr(settings_routes.deco_client, read)()
    sent.assert_not_called()


def test_a_local_test_without_an_address_sends_nothing(client, monkeypatch):
    login = MagicMock()
    monkeypatch.setattr(DecoClient, "authenticate", login)
    body = {**LOGIN, "mode": "local", "local_endpoint": None}
    reply = client.post("/api/settings/deco/test", json=body).json()
    assert reply["success"] is False
    assert "DECO_LOCAL_ENDPOINT" in reply["message"]
    login.assert_not_called()


def test_saving_credentials_ends_the_local_session(client):
    deco = settings_routes.deco_client
    deco._stok, deco._sysauth, deco._local_logged = "old", "old", True
    client.post(
        "/api/settings/deco/credentials",
        json={**LOGIN, "mode": "local", "local_endpoint": "http://192.168.50.1"},
    )
    assert (deco._stok, deco._sysauth, deco._local_logged) == ("", "", False)


@pytest.mark.parametrize(
    "endpoint",
    [
        "ftp://192.168.50.1",
        "http://192.168.50.1/admin",
        "http://192.168.50.1?x=1",
        "http://192.168.50.1#x",
        "http://user@192.168.50.1",
        "http://127.0.0.1:2026",
        "http://169.254.169.254",
        "http://0.0.0.0",
        "http://8.8.8.8",
        "http://[::1]",
        "http://[::ffff:127.0.0.1]:2026",
        "http://[::ffff:169.254.169.254]",
        "http://192.168.50.1:port",
        "192.168.50.1",
    ],
)
@pytest.mark.parametrize("route", ["test", "credentials"])
def test_an_address_outside_the_lan_is_refused(client, monkeypatch, route, endpoint):
    login = MagicMock()
    monkeypatch.setattr(DecoClient, "authenticate", login)
    body = {**LOGIN, "mode": "local", "local_endpoint": endpoint}
    response = client.post(f"/api/settings/deco/{route}", json=body)
    assert response.status_code == 400
    login.assert_not_called()


@pytest.mark.parametrize("address, status", [("192.168.50.1", 200), ("8.8.8.8", 400)])
def test_a_name_is_judged_by_its_address(client, monkeypatch, address, status):
    found = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 80))]
    monkeypatch.setattr(settings_routes.socket, "getaddrinfo", lambda *a, **k: found)
    monkeypatch.setattr(DecoClient, "authenticate", MagicMock())
    body = {**LOGIN, "mode": "local", "local_endpoint": "http://deco.example"}
    assert client.post("/api/settings/deco/test", json=body).status_code == status


def test_a_failed_local_test_does_not_quote_the_answer(client, monkeypatch):
    seen = []

    def fail(self, username, password):
        seen.append(self._http_session.max_redirects)
        raise APIConnectionError("Response: private page")

    monkeypatch.setattr(DecoClient, "authenticate", fail)
    body = {**LOGIN, "mode": "local", "local_endpoint": "http://192.168.50.1"}
    reply = client.post("/api/settings/deco/test", json=body).json()
    assert reply["success"] is False
    assert reply["message"] == "Connection failed: the address did not answer like a Deco."
    assert seen == [0]  # and it follows no redirect


@pytest.mark.parametrize(
    "error, reason",
    [
        (requests.exceptions.ConnectTimeout("private detail"), "did not answer in time"),
        (requests.exceptions.ConnectionError("private detail"), "could not be reached"),
        (requests.exceptions.TooManyRedirects("private detail"), "redirects"),
        (InvalidCredentialsError("private detail"), "refused the login"),
    ],
)
def test_a_failed_local_test_says_why(client, monkeypatch, caplog, error, reason):
    monkeypatch.setattr(DecoClient, "_authenticate_local", MagicMock(side_effect=error))
    body = {**LOGIN, "mode": "local", "local_endpoint": "http://192.168.50.1"}
    reply = client.post("/api/settings/deco/test", json=body)
    assert reason in reply.json()["message"]
    assert reason in caplog.text
    assert "private detail" not in reply.text + caplog.text


def test_a_failed_local_test_names_a_missing_package(client, monkeypatch):
    monkeypatch.setattr("services.deco_client.HAS_CRYPTO", False)
    body = {**LOGIN, "mode": "local", "local_endpoint": "http://192.168.50.1"}
    reply = client.post("/api/settings/deco/test", json=body).json()
    assert "pycryptodome" in reply["message"]


def test_two_factor_cookie_is_stored_and_not_returned(client, db, monkeypatch):
    with db.get_connection() as conn:
        store_encrypted_setting(conn, "alarm_com_credentials", {"username": "owner"})
    alarm = MagicMock(username="owner")
    alarm.submit_otp = AsyncMock(
        return_value={"success": True, "two_factor_cookie": "cookie-value"}
    )
    monkeypatch.setattr(alarm_routes, "alarm_com_client", alarm)
    monkeypatch.setattr(alarm_routes, "db", db)

    reply = client.post("/api/alarm-com/otp/submit", json={"code": "000000"})
    assert reply.status_code == 200
    assert "cookie-value" not in reply.text
    with db.get_connection() as conn:
        saved = load_encrypted_setting(conn, "alarm_com_credentials")
    assert saved["two_factor_cookie"] == "cookie-value"


@pytest.fixture
def env_alarm(db, monkeypatch):
    """An Alarm.com login that comes only from the environment, with an empty database."""
    monkeypatch.setenv("ALARM_COM_USERNAME", "owner")
    monkeypatch.setenv("ALARM_COM_PASSWORD", "not-a-real-password")
    monkeypatch.delenv("ALARM_COM_2FA_COOKIE", raising=False)
    monkeypatch.setattr(alarm_routes, "db", db)
    alarm = AlarmComClient()
    alarm.submit_otp = AsyncMock(
        return_value={"success": True, "two_factor_cookie": "cookie-value"}
    )
    monkeypatch.setattr(alarm_routes, "alarm_com_client", alarm)

    def restart():
        fresh = AlarmComClient()
        monkeypatch.setattr(alarm_routes, "alarm_com_client", fresh)
        alarm_routes.load_alarm_com_credentials_on_startup()
        return fresh.two_factor_cookie

    return restart


def test_two_factor_cookie_survives_a_restart_with_an_environment_login(
    client, env_alarm, monkeypatch
):
    reply = client.post("/api/alarm-com/otp/submit", json={"code": "000000"})
    assert reply.status_code == 200
    assert "cookie-value" not in reply.text
    assert env_alarm() == "cookie-value"
    monkeypatch.setenv("ALARM_COM_USERNAME", "someone-else")
    assert env_alarm() == ""


def test_a_login_says_when_its_cookie_could_not_be_stored(client, env_alarm, monkeypatch):
    monkeypatch.setattr(
        alarm_routes, "store_encrypted_setting", MagicMock(side_effect=OSError("disk"))
    )
    reply = client.post("/api/alarm-com/otp/submit", json={"code": "000000"})
    assert reply.status_code == 200
    assert reply.json()["success"]
    assert reply.json()["cookie_saved"] is False
    assert "could not be stored" in reply.json()["message"]
    assert "cookie-value" not in reply.text


def test_alarm_library_is_installed():
    """The client imports it inside its methods, so a missing pin shows only at login."""
    from pyalarmdotcomajax import AlarmController
    from pyalarmdotcomajax.const import OtpType
    from pyalarmdotcomajax.exceptions import AuthenticationFailed, OtpRequired

    assert callable(AlarmController)
    assert issubclass(AuthenticationFailed, Exception)
    assert issubclass(OtpRequired, Exception)
    assert len({OtpType.app, OtpType.sms, OtpType.email}) == 3
