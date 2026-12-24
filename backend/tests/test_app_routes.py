"""The device, group, event and health routes over HTTP, on a temporary database."""

import asyncio
import logging
import os
import sqlite3
import subprocess
import sys
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import main  # noqa: E402
from db import (  # noqa: E402
    Database,
    DeviceGroupMemberRepository,
    DeviceGroupRepository,
    NetworkDeviceRepository,
)
from routes import events as events_routes  # noqa: E402
from services import EventService, NetworkDeviceService  # noqa: E402
from services.polling_service import BackgroundPoller  # noqa: E402
from startup_harness import started_app  # noqa: E402


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr("middleware.auth.HOMESENTINEL_API_KEY", "")
    db = Database(str(tmp_path / "test.db"))
    db.run_migrations()
    devices = NetworkDeviceRepository(db)
    devices.create_or_update("device-1", "00:00:5e:00:53:01", "192.0.2.10")
    monkeypatch.setattr(main, "db", db)
    monkeypatch.setattr(main, "device_service", NetworkDeviceService(db))
    monkeypatch.setattr(main, "group_repo", DeviceGroupRepository(db))
    monkeypatch.setattr(main, "member_repo", DeviceGroupMemberRepository(db))
    monkeypatch.setattr(main, "polling_manager", None)
    monkeypatch.setattr(events_routes, "event_service", EventService(db))
    monkeypatch.setattr(events_routes, "device_repo", devices)
    monkeypatch.setattr(events_routes, "db", db)
    yield TestClient(main.app)
    db.close()


# Events and alerts


def test_alert_list_and_stats_are_not_read_as_device_ids(client):
    service = events_routes.event_service
    event_id = service.record_event("device-1", "new_device")
    alert_id = service.create_alert("device-1", event_id, "new_device")

    alerts = client.get("/api/events/alerts?limit=10")
    assert alerts.status_code == 200
    assert [a["alert_id"] for a in alerts.json()["alerts"]] == [alert_id]

    stats = client.get("/api/events/stats")
    assert stats.status_code == 200
    assert stats.json() == service.get_event_stats()


def test_device_events_still_work(client):
    events_routes.event_service.record_event("device-1", "online")
    found = client.get("/api/events/device-1")
    assert found.status_code == 200
    assert found.json()["total"] == 1
    assert client.get("/api/events/no-such-device").status_code == 404


# Devices and groups


@pytest.mark.parametrize(
    "method, path, body",
    [
        ("PUT", "/api/devices/missing", {"notes": "x"}),
        ("GET", "/api/device-groups/missing", None),
        ("PUT", "/api/device-groups/missing", {"name": "x"}),
        ("DELETE", "/api/device-groups/missing", None),
        ("POST", "/api/device-groups/missing/members", {"device_id": "device-1"}),
        ("DELETE", "/api/device-groups/missing/members/device-1", None),
    ],
)
def test_a_missing_device_or_group_is_404(client, method, path, body):
    assert client.request(method, path, json=body).status_code == 404


def test_empty_text_clears_a_device_field(client):
    path = "/api/devices/device-1"
    full = {
        "friendly_name": "Desk lamp",
        "device_type": "light",
        "notes": "By the door",
    }
    assert client.put(path, json=full).json()["notes"] == "By the door"

    cleared = client.put(path, json={"notes": "", "friendly_name": ""}).json()
    assert cleared["notes"] == ""
    assert cleared["friendly_name"] == ""
    assert cleared["device_type"] == "light"  # not sent, so not touched


# Health


@pytest.mark.parametrize("damage", ["corrupt", "missing"])
def test_health_reads_the_database(client, monkeypatch, tmp_path, damage):
    assert client.get("/api/health").json()["database"] == "connected"
    broken = tmp_path / "broken.db"
    if damage == "corrupt":
        broken.write_text("this is not a database" * 100)
    monkeypatch.setattr(main, "db", MagicMock(db_path=str(broken)))
    assert client.get("/api/health").status_code == 503


def test_health_answers_while_the_database_is_in_use(client):
    writer = sqlite3.connect(main.db.db_path)
    try:
        writer.execute("BEGIN IMMEDIATE")
        with main.db.lock:  # a long job holds the shared connection
            assert client.get("/api/health").status_code == 200
    finally:
        writer.close()


@pytest.fixture
def poller(monkeypatch):
    """Poller status and a clock the test controls."""
    status = {
        "is_home": True,
        "auto_scan_paused": False,
        "last_error": None,
        "scan_count": 4,
        "polling_interval": 60,
    }
    clock = MagicMock(monotonic=MagicMock(return_value=1000.0))
    monkeypatch.setattr(main, "time", clock)
    monkeypatch.setattr(main, "_scan_progress", (None, 0.0, 0))
    manager = MagicMock()
    manager.get_status.side_effect = lambda: dict(status)

    def after(seconds, **changes):
        monkeypatch.setattr(main, "polling_manager", manager)
        clock.monotonic.return_value += seconds
        status.update(changes)

    return after


def test_health_fails_when_scans_stop(client, poller):
    poller(0)
    assert client.get("/api/health").status_code == 200
    poller(600)
    assert client.get("/api/health").status_code == 200  # a slow scan is not a stall
    poller(61)
    assert client.get("/api/health").status_code == 503
    poller(1, scan_count=5)
    assert client.get("/api/health").status_code == 200


@pytest.mark.parametrize(
    "state",
    [{"is_home": False}, {"auto_scan_paused": True}],
)
def test_health_ignores_scans_that_are_not_due(client, poller, state):
    poller(0)
    client.get("/api/health")
    poller(5000, **state)
    assert client.get("/api/health").status_code == 200


def test_health_shows_failing_scans_without_the_reason(client, poller):
    poller(0, last_scan_time="2026-12-24T10:00:00")
    body = client.get("/api/health").json()
    assert (body["status"], body["scans_failing"]) == ("healthy", False)
    assert body["last_scan_time"] == "2026-12-24T10:00:00"
    poller(1, last_error="Gateway 192.0.2.1 unreachable")
    reply = client.get("/api/health")
    assert reply.status_code == 200
    assert reply.json()["status"] == "degraded"
    assert "192.0.2.1" not in reply.text


def test_health_with_a_poller_whose_scans_fail(client, poller, monkeypatch):
    service = MagicMock()
    service.scan_and_update.return_value = {"devices_found": 0, "error": "scan broke"}
    real = BackgroundPoller(service)
    real.is_home = True
    poller(0)
    monkeypatch.setattr(main.polling_manager, "get_status", real.get_status)

    for _ in range(3):  # failing is not hanging, so no restart
        main.time.monotonic.return_value += 500
        asyncio.run(real._perform_scan())
        reply = client.get("/api/health")
        assert reply.status_code == 200
        assert reply.json()["status"] == "degraded"
    assert real.last_error == "scan broke"
    assert real.scan_count == 0
    assert real.last_scan_time is None

    main.time.monotonic.return_value += 661  # the next scan hangs
    assert client.get("/api/health").status_code == 503


def test_scan_now_reports_a_failed_scan(client, monkeypatch):
    service = MagicMock()
    service.scan_and_update.return_value = {"devices_found": 0, "error": "scan broke"}
    monkeypatch.setattr(main, "device_service", service)
    assert client.post("/api/devices/scan-now").status_code == 500


def test_a_shorter_interval_does_not_look_like_a_stall(client, poller):
    """The poller finishes the sleep it is in before it uses the new interval."""
    poller(0, polling_interval=3600)
    client.get("/api/health")
    poller(1000, polling_interval=60)
    assert client.get("/api/health").status_code == 200


# Settings read at startup


@pytest.mark.parametrize("env, expected", [(None, 300), ("120", 120)])
def test_saved_polling_interval_is_used_after_a_restart(
    tmp_path, monkeypatch, env, expected
):
    monkeypatch.delenv("POLLING_INTERVAL_SECONDS", raising=False)
    if env:
        monkeypatch.setenv("POLLING_INTERVAL_SECONDS", env)
    path = tmp_path / "test.db"
    db = Database(str(path))
    db.run_migrations()
    NetworkDeviceService(db).set_polling_interval(300)
    db.close()

    with started_app(monkeypatch, path):
        assert main.polling_manager.initialize.call_args.args[1] == expected


def test_polling_config_reports_the_running_interval(client, monkeypatch):
    manager = MagicMock()
    manager.get_status.return_value = {"polling_interval": 120}
    monkeypatch.setattr(main, "polling_manager", manager)
    assert client.get("/api/config/polling").json()["interval"] == 120


def _import_main(level):
    code = (
        "import logging, main; root = logging.getLogger(); "
        "print(root.level, logging.getLogger('urllib3').level)"
    )
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=os.path.dirname(os.path.abspath(main.__file__)),
        env={**os.environ, "LOG_LEVEL": level},
        capture_output=True,
        text=True,
    )


def test_log_level_is_applied():
    """urllib3 stays at INFO: its DEBUG lines hold addresses with session tokens."""
    quiet = _import_main("warning")
    assert quiet.stdout.split() == [str(logging.WARNING)] * 2
    loud = _import_main("DEBUG")
    assert loud.stdout.split() == [str(logging.DEBUG), str(logging.INFO)]


def test_unknown_log_level_is_refused():
    result = _import_main("chatty")
    assert result.returncode != 0
    assert "LOG_LEVEL must be one of" in result.stderr
