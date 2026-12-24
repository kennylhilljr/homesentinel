"""Another website must not reach the API through the owner's browser."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import main
from middleware import auth
from middleware.local_requests import LocalRequestMiddleware

DEFAULT_ORIGINS = ["http://localhost:2026", "https://localhost:8443"]


@pytest.fixture(autouse=True)
def no_api_key(monkeypatch):
    monkeypatch.setattr(auth, "HOMESENTINEL_API_KEY", "")


@pytest.fixture
def make_client():
    def build(origins=DEFAULT_ORIGINS):
        app = FastAPI()
        app.add_middleware(LocalRequestMiddleware, allowed_origins=origins)

        @app.api_route("/api/thing", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
        def thing():
            return {"ok": True}

        return TestClient(app)

    return build


@pytest.mark.parametrize(
    "host",
    [
        "localhost:8443",
        "localhost:2026",
        "127.0.0.1:2026",
        "[::1]:8443",
        "192.0.2.10:8443",
        "backend:8443",
        "homesentinel.local:8443",
        "homesentinel.lan:8443",
    ],
)
def test_documented_addresses_work(make_client, host):
    client = make_client()
    assert client.get("/api/thing", headers={"Host": host}).status_code == 200
    same_page = {"Host": host, "Origin": f"https://{host}"}
    assert client.post("/api/thing", headers=same_page).status_code == 200


@pytest.mark.parametrize(
    "host", ["attacker.example", "127.0.0.1.attacker.example:8443", "local.example."]
)
def test_rebound_host_name_is_refused(make_client, host):
    response = make_client().get("/api/thing", headers={"Host": host})
    assert response.status_code == 403
    assert "CORS_ORIGINS" in response.json()["detail"]


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
@pytest.mark.parametrize(
    "origin", ["https://attacker.example", "null", "http://localhost:9999", "http://["]
)
def test_write_from_another_site_is_refused(make_client, method, origin):
    headers = {"Host": "localhost:8443", "Origin": origin}
    response = make_client().request(method, "/api/thing", headers=headers)
    assert response.status_code == 403


def test_write_without_origin_is_allowed(make_client):
    """curl and scripts send no Origin. A browser always does for another site's write."""
    headers = {"Host": "localhost:8443"}
    assert make_client().post("/api/thing", headers=headers).status_code == 200


def test_cors_origins_names_an_extra_address(make_client):
    client = make_client(["https://home.example:8443"])
    headers = {"Host": "home.example:8443", "Origin": "https://home.example:8443"}
    assert client.post("/api/thing", headers=headers).status_code == 200
    from_there = {"Host": "localhost:8443", "Origin": "https://home.example:8443"}
    assert client.post("/api/thing", headers=from_there).status_code == 200


def test_api_key_replaces_the_check(make_client, monkeypatch):
    monkeypatch.setattr(auth, "HOMESENTINEL_API_KEY", "test-key-not-a-secret")
    headers = {"Host": "home.example"}
    assert make_client().get("/api/thing", headers=headers).status_code == 200


def test_the_real_app_uses_the_check():
    client = TestClient(main.app)
    rebound = client.get("/api/no-such-route", headers={"Host": "attacker.example"})
    assert rebound.status_code == 403
    write = client.post(
        "/api/network/auto-scan?enabled=false",
        headers={"Host": "localhost:8443", "Origin": "https://attacker.example"},
    )
    assert write.status_code == 403


@pytest.mark.parametrize(
    "path", ["/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"]
)
def test_api_description_needs_the_key(monkeypatch, path):
    client = TestClient(main.app)
    assert client.get(path).status_code == 200  # no key set
    monkeypatch.setattr(auth, "HOMESENTINEL_API_KEY", "test-key-not-a-secret")
    assert client.get(path).status_code == 401
    with_key = client.get(path, headers={"X-API-Key": "test-key-not-a-secret"})
    assert with_key.status_code == 200
