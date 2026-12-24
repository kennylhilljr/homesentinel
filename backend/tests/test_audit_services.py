"""Regression tests for the scanner, database and service fixes from the audit."""

import asyncio
import subprocess
import sys
import types
import uuid
from datetime import datetime, timedelta, timezone
from unittest import mock

import pytest
import requests

from db import Database
from services import deco_client as deco
from services import polling_service
from services.alarm_com_client import (
    MAX_AUTH_RETRY_SECONDS as MAX_AUTH,
    MAX_ERROR_RETRY_SECONDS as MAX_ERROR,
    AlarmComAPIError,
    AlarmComAuthError,
    AlarmComClient,
)
from services.device_scanner import (
    SOURCE_FAILURE_GRACE_SCANS,
    DeviceInfo,
    NetworkDeviceService,
)
from services.digest_service import DigestService
from services.event_service import EventService
from services.health_service import NetworkHealthService
from services.local_service_monitor import LocalServiceMonitor
from services.retention_cleanup import RetentionCleanupService
from services.retention_scheduler import RetentionScheduler
from services.speedtest_service import SpeedTestService

SUBNET = "192.168.1.0/24"
ARP_MAC = "aa:bb:cc:00:00:01"
DECO_MAC = "aa:bb:cc:00:00:02"


@pytest.fixture
def db(tmp_path):
    database = Database(str(tmp_path / "test.db"))
    database.run_migrations()
    yield database
    database.close()


@pytest.fixture
def events(db):
    return EventService(db)


@pytest.fixture
def scanner(db, events):
    service = NetworkDeviceService(db)
    service.set_event_service(events)
    service.arp_scanner = mock.MagicMock()
    service.arp_scanner.scan_subnet.return_value = [DeviceInfo(ARP_MAC, "192.168.1.10")]
    service.dhcp_parser.parse_dhcp_leases = lambda: []
    service.oui_service = mock.MagicMock()
    service.oui_service.lookup_vendor.return_value = "Unknown Vendor"
    return service


def _deco(clients):
    client = mock.MagicMock()
    client.get_client_list_local.return_value = clients
    client.get_topology_local.return_value = {"nodes": []}
    return client


def _types(events, scanner, mac):
    device_id = scanner.get_device_by_mac(mac)["device_id"]
    return sorted(e["event_type"] for e in events.get_events(device_id=device_id))


def test_a_device_only_the_mesh_sees_raises_a_new_device_alert(scanner, events):
    scanner._deco_client = _deco([{"mac": DECO_MAC, "ip": "192.168.1.20"}])
    scanner.scan_and_update(SUBNET)

    device_id = scanner.get_device_by_mac(DECO_MAC)["device_id"]
    alerts = events.get_alerts(device_id=device_id)
    assert [a["alert_type"] for a in alerts] == ["new_device"]


def test_a_returning_device_gets_a_connected_event(scanner, events):
    present = scanner.arp_scanner.scan_subnet.return_value
    other = [DeviceInfo(DECO_MAC, "192.168.1.20")]
    for found in (present, other, present):
        scanner.arp_scanner.scan_subnet.return_value = found
        scanner.scan_and_update(SUBNET)

    assert _types(events, scanner, ARP_MAC) == [
        "connected",
        "disconnected",
        "new_device",
    ]


def test_a_failed_source_does_not_take_its_devices_offline(scanner, events):
    mesh = scanner._deco_client = _deco([{"mac": DECO_MAC, "ip": "192.168.1.20"}])
    scanner.scan_and_update(SUBNET)
    mesh.get_client_list_local.side_effect = TimeoutError("deco")

    for _ in range(SOURCE_FAILURE_GRACE_SCANS - 1):
        scanner.scan_and_update(SUBNET)
    assert scanner.get_device_by_mac(DECO_MAC)["status"] == "online"

    # A source that stays broken cannot keep a departed device online for ever.
    scanner.scan_and_update(SUBNET)
    assert scanner.get_device_by_mac(DECO_MAC)["status"] == "offline"


def test_a_device_leaves_at_once_when_the_sources_that_saw_it_work(scanner):
    scanner._deco_client = _deco([{"mac": DECO_MAC, "ip": "192.168.1.20"}])
    scanner.arp_scanner.scan_subnet.return_value = [
        DeviceInfo(ARP_MAC, "192.168.1.10"),
        DeviceInfo("aa:bb:cc:00:00:03", "192.168.1.30"),
    ]
    scanner.scan_and_update(SUBNET)
    scanner._deco_client.get_client_list_local.side_effect = TimeoutError("deco")
    scanner.arp_scanner.scan_subnet.return_value = [DeviceInfo(ARP_MAC, "192.168.1.10")]
    scanner.scan_and_update(SUBNET)

    assert scanner.get_device_by_mac("aa:bb:cc:00:00:03")["status"] == "offline"


def _offline_records(events, scanner):
    device_id = scanner.get_device_by_mac(ARP_MAC)["device_id"]
    return (
        [e["event_type"] for e in events.get_events(device_id=device_id)].count(
            "disconnected"
        ),
        [a["alert_type"] for a in events.get_alerts(device_id=device_id)].count(
            "device_offline"
        ),
    )


def _lose_the_first_device(scanner):
    scanner.scan_and_update(SUBNET)
    scanner.arp_scanner.scan_subnet.return_value = [
        DeviceInfo(DECO_MAC, "192.168.1.20")
    ]


def test_a_failed_alert_write_is_tried_again(scanner, events, monkeypatch):
    _lose_the_first_device(scanner)
    with monkeypatch.context() as broken:
        broken.setattr(events, "create_alert", mock.Mock(side_effect=OSError("full")))
        for _ in range(3):
            scanner.scan_and_update(SUBNET)
    assert scanner.get_device_by_mac(ARP_MAC)["status"] == "online"
    assert _offline_records(events, scanner) == (0, 0)

    scanner.scan_and_update(SUBNET)
    assert scanner.get_device_by_mac(ARP_MAC)["status"] == "offline"
    assert _offline_records(events, scanner) == (1, 1)


def test_a_failed_status_change_saves_no_event_or_alert(scanner, events, monkeypatch):
    _lose_the_first_device(scanner)
    with monkeypatch.context() as broken:
        broken.setattr(
            scanner.device_repo, "mark_offline", mock.Mock(side_effect=OSError("full"))
        )
        assert "full" in scanner.scan_and_update(SUBNET)["error"]
    assert scanner.get_device_by_mac(ARP_MAC)["status"] == "online"
    assert _offline_records(events, scanner) == (0, 0)

    scanner.scan_and_update(SUBNET)
    assert _offline_records(events, scanner) == (1, 1)


def _records(events, scanner, mac, event_type):
    device_id = scanner.get_device_by_mac(mac)["device_id"]
    return (
        [e["event_type"] for e in events.get_events(device_id=device_id)].count(
            event_type
        ),
        [a["alert_type"] for a in events.get_alerts(device_id=device_id)].count(
            event_type
        ),
    )


def test_a_failed_new_device_alert_is_tried_again(scanner, events, monkeypatch):
    scanner.arp_scanner.scan_subnet.return_value = [
        DeviceInfo(ARP_MAC, "192.168.1.10"),
        DeviceInfo(DECO_MAC, "192.168.1.20"),
    ]
    create_alert = events.create_alert

    def fail_for_the_first(**kwargs):
        if kwargs["device_id"] == first_id:
            raise OSError("full")
        return create_alert(**kwargs)

    first_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, ARP_MAC))
    with monkeypatch.context() as broken:
        broken.setattr(events, "create_alert", fail_for_the_first)
        result = scanner.scan_and_update(SUBNET)
    assert "error" not in result
    assert scanner.get_device_by_mac(ARP_MAC) is None
    assert events.get_events(device_id=first_id) == []
    assert _records(events, scanner, DECO_MAC, "new_device") == (1, 1)

    scanner.scan_and_update(SUBNET)
    scanner.scan_and_update(SUBNET)
    assert _records(events, scanner, ARP_MAC, "new_device") == (1, 1)


def test_a_failed_connected_event_is_tried_again(scanner, events, monkeypatch):
    present = scanner.arp_scanner.scan_subnet.return_value
    _lose_the_first_device(scanner)
    scanner.scan_and_update(SUBNET)
    scanner.arp_scanner.scan_subnet.return_value = present

    with monkeypatch.context() as broken:
        broken.setattr(events, "record_event", mock.Mock(side_effect=OSError("full")))
        assert "error" not in scanner.scan_and_update(SUBNET)
    assert scanner.get_device_by_mac(ARP_MAC)["status"] == "offline"

    scanner.scan_and_update(SUBNET)
    scanner.scan_and_update(SUBNET)
    assert scanner.get_device_by_mac(ARP_MAC)["status"] == "online"
    assert _records(events, scanner, ARP_MAC, "connected")[0] == 1


def test_a_scan_keeps_the_name_the_user_gave(scanner):
    scanner.arp_scanner.scan_subnet.return_value = [
        DeviceInfo(ARP_MAC, "192.168.1.10", hostname="printer.lan")
    ]
    scanner.scan_and_update(SUBNET)
    device_id = scanner.get_device_by_mac(ARP_MAC)["device_id"]
    scanner.update_device_friendly_name(device_id, "Office printer")
    scanner.scan_and_update(SUBNET)

    device = scanner.get_device_by_mac(ARP_MAC)
    assert device["friendly_name"] == "Office printer"
    assert device["hostname"] == "printer.lan"


def test_digest_counts_events_written_by_the_event_service(db, scanner, events):
    scanner.scan_and_update(SUBNET)
    device_id = scanner.get_device_by_mac(ARP_MAC)["device_id"]
    events.record_event(device_id, "disconnected")

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    digest = DigestService(db).compute_daily_digest(today)
    assert digest["new_devices_count"] == 1
    assert digest["offline_events"] == 1


def test_presence_history_when_the_day_ends_online(scanner, events):
    scanner.scan_and_update(SUBNET)
    device_id = scanner.get_device_by_mac(ARP_MAC)["device_id"]
    events.record_event(device_id, "connected")

    today = events.get_presence_history(device_id)["history"][-1]
    assert any(today["hourly"])


def test_health_score_ignores_an_empty_signal_reading(db):
    with db.write_connection() as conn:
        for test_id, when, rsrp in (("a", "-2 hours", -90), ("b", "-1 hours", "")):
            conn.execute(
                "INSERT INTO speed_tests (test_id, download_mbps, upload_mbps, "
                "ping_ms, cellular_rsrp, timestamp) "
                "VALUES (?, 1, 1, 1, ?, datetime('now', ?))",
                (test_id, rsrp, when),
            )
        conn.commit()

    signal = NetworkHealthService(db).compute_health_score()["breakdown"]["signal"]
    assert signal["detail"].startswith("-90")


def test_an_empty_signal_reading_is_stored_as_none():
    router = mock.MagicMock()
    router.get_system_info.return_value = {"rsrp": ""}
    service = SpeedTestService(db=None, chester_client=router, chester_service=router)
    assert service._get_cellular_snapshot()["cellular_rsrp"] is None


def test_a_failed_group_of_writes_is_rolled_back(db):
    with db.write_connection() as conn:
        conn.execute("CREATE TABLE t (x)")
        conn.commit()
    with pytest.raises(Exception):
        with db.write_connection() as conn:
            conn.execute("INSERT INTO t VALUES (1)")
            conn.execute("INSERT INTO missing VALUES (1)")
    with db.write_connection() as conn:
        conn.commit()
        assert conn.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 0


def test_an_interrupted_migration_leaves_nothing_behind(tmp_path, monkeypatch):
    folder = tmp_path / "migrations"
    folder.mkdir()
    (folder / "001.sql").write_text("CREATE TABLE t (x);")
    (folder / "002.sql").write_text(
        "ALTER TABLE t ADD COLUMN y;\nINSERT INTO missing VALUES (1);"
    )
    monkeypatch.setattr("db.MIGRATIONS_PATH", str(folder))
    database = Database(str(tmp_path / "m.db"))
    with pytest.raises(Exception):
        database.run_migrations()

    (folder / "002.sql").write_text("ALTER TABLE t ADD COLUMN y;")
    database.run_migrations()  # would fail with "duplicate column" if half applied
    database.close()


def test_cleanup_keeps_an_event_just_inside_the_retention_period(db, scanner, events):
    scanner.scan_and_update(SUBNET)
    device_id = scanner.get_device_by_mac(ARP_MAC)["device_id"]
    events.record_event(device_id, "connected")
    events.record_event(device_id, "disconnected")
    with db.write_connection() as conn:
        for event_type, age, shift in (
            ("connected", "-90 days", "+1 minutes"),
            ("disconnected", "-91 days", "+0 minutes"),
        ):
            conn.execute(
                "UPDATE device_events SET timestamp = datetime('now', ?, ?) "
                "WHERE event_type = ?",
                (age, shift, event_type),
            )
        conn.commit()

    RetentionCleanupService(db).cleanup_all(90)
    assert _types(events, scanner, ARP_MAC) == ["connected", "new_device"]


def test_a_late_nightly_cleanup_still_runs(db):
    async def job():
        scheduler = RetentionScheduler(db)
        await scheduler.start()
        try:
            return scheduler.scheduler.get_job("retention_cleanup")
        finally:
            scheduler.scheduler.shutdown(wait=False)

    cleanup = asyncio.run(job())
    assert cleanup.misfire_grace_time is None
    assert cleanup.coalesce is True


@pytest.mark.parametrize(
    "runner, reason",
    [
        (mock.Mock(side_effect=subprocess.TimeoutExpired("lsof", 3)), "TimeoutExpired"),
        (mock.Mock(return_value=subprocess.CompletedProcess([], 2, "", "no")), "2"),
    ],
)
def test_a_failed_lsof_is_reported_and_not_recorded(db, caplog, runner, reason):
    monitor = LocalServiceMonitor(db, runner=runner)
    result = monitor.snapshot()
    assert monitor.get_events() == []
    assert reason in result["listeners_error"]
    assert reason in caplog.text


def test_a_failed_scan_is_reported_by_the_poller():
    service = mock.Mock()
    service.scan_and_update.return_value = {"error": "database is locked"}
    poller = polling_service.BackgroundPoller(service)
    asyncio.run(poller._perform_scan())

    assert "database is locked" in poller.last_error
    assert poller.last_scan_time is None


def test_a_lasting_gateway_outage_shows_in_the_status(caplog):
    poller = polling_service.BackgroundPoller(mock.Mock())
    down = {"is_home": False, "method": "none", "detail": "unreachable"}
    for _ in range(polling_service.GATEWAY_FAILURES_BEFORE_ERROR):
        poller._note_home_status(down)
    assert "Gateway unreachable" in poller.last_error
    assert "Gateway down" in caplog.text

    poller._note_home_status({"is_home": True, "method": "gateway", "detail": "ok"})
    assert poller.last_error is None


def test_one_slow_ping_does_not_count_as_away(monkeypatch):
    output = "time=40.1 ms\ntime=1.2 ms\ntime=1.4 ms\n"
    monkeypatch.setattr(
        polling_service.subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess([], 0, output, ""),
    )
    assert polling_service.check_home_network()["is_home"] is True


def test_no_local_login_is_attempted_without_a_configured_address(monkeypatch):
    monkeypatch.delenv("DECO_LOCAL_ENDPOINT", raising=False)
    sent = mock.Mock()
    monkeypatch.setattr(requests.Session, "send", sent)
    client = deco.DecoClient(use_cloud=True)
    client.password = "test-password"

    with pytest.raises(deco.APIConnectionError, match="DECO_LOCAL_ENDPOINT"):
        client.get_client_list_local()
    sent.assert_not_called()


def test_the_configured_address_is_used_in_cloud_mode(monkeypatch):
    monkeypatch.setenv("DECO_LOCAL_ENDPOINT", "http://192.0.2.5")
    assert deco.DecoClient(use_cloud=True).local_endpoint == "http://192.0.2.5"


def test_cloud_errors_do_not_carry_the_session_token(monkeypatch):
    client = deco.DecoClient(use_cloud=True)
    client._session_token = "SECRET-TOKEN"
    client._token_expiry = datetime.now() + timedelta(hours=1)

    def fail(url, **kwargs):
        raise requests.exceptions.ConnectionError(f"cannot reach {url}")

    monkeypatch.setattr(client._http_session, "post", fail)
    with pytest.raises(deco.APIConnectionError) as error:
        client._cloud_request("getDeviceList")
    assert "SECRET-TOKEN" not in str(error.value)
    assert error.value.__suppress_context__


def _local_client_with_token():
    client = deco.DecoClient(use_cloud=False, local_endpoint="http://192.0.2.5")
    client._local_logged = True
    client._stok = "SECRET-TOKEN"
    client._encryption = mock.MagicMock()
    client._encryption.aes_encrypt.return_value = "data"
    client._encryption.get_signature.return_value = "sign"
    client.username, client.password = "admin", "test-password"
    return client


def test_local_errors_do_not_carry_the_session_token(monkeypatch, caplog):
    client = _local_client_with_token()

    def fail(url, **kwargs):
        raise requests.exceptions.ConnectionError(f"cannot reach {url}")

    monkeypatch.setattr(client._http_session, "post", fail)
    with pytest.raises(deco.APIConnectionError) as error:
        client._local_encrypted_request("admin/client", "{}")
    assert "SECRET-TOKEN" not in str(error.value) + caplog.text
    assert error.value.__suppress_context__


def test_a_rejected_local_session_does_not_log_the_token(monkeypatch, caplog):
    client = _local_client_with_token()
    monkeypatch.setattr(
        client._http_session,
        "post",
        lambda url, **kwargs: mock.Mock(status_code=403, text=f"Forbidden: {url}"),
    )
    with pytest.raises(deco.APIConnectionError) as error:
        client._local_encrypted_request("admin/client", "{}", _retry=True)
    assert "403" in caplog.text
    assert "SECRET-TOKEN" not in str(error.value) + caplog.text


@pytest.mark.parametrize("step", ["password RSA keys", "auth sequence"])
def test_a_wrong_local_address_is_named_without_the_reply(monkeypatch, step):
    client = deco.DecoClient(use_cloud=False, local_endpoint="http://192.0.2.5")
    keys = mock.Mock(status_code=200)
    keys.json.return_value = {"result": {"password": ["ab", "01"]}}
    wrong = mock.Mock(status_code=404, text="<html>REPLY-BODY</html>")
    wrong.json.side_effect = ValueError("REPLY-BODY")
    replies = [wrong] if step == "password RSA keys" else [keys, wrong]
    monkeypatch.setattr(client._http_session, "post", lambda *a, **k: replies.pop(0))

    with pytest.raises(deco.APIConnectionError) as error:
        client._authenticate_local("admin", "test-password")
    message = str(error.value)
    assert step in message and "HTTP 404" in message and "main Deco" in message
    assert "REPLY-BODY" not in message


def test_stale_per_node_clients_expire(monkeypatch):
    client = deco.DecoClient(use_cloud=False, local_endpoint="http://192.0.2.5")
    monkeypatch.setattr(client, "get_topology_local", lambda: {})
    monkeypatch.setattr(deco, "_per_node_clients", {"x": {"mac": "x"}})
    monkeypatch.setattr(deco, "_per_node_read_at", 0.0)
    assert client._clients_from_node_topology() == []


class _OtpRequired(Exception):
    pass


class _AuthenticationFailed(Exception):
    pass


@pytest.fixture
def alarm(monkeypatch):
    """A client over a fake library. `outcomes` is what each login raises in
    turn, the last one repeating; `logins` counts the attempts."""
    logins, outcomes = [], []

    class Controller:
        def __init__(self, **kwargs):
            pass

        async def async_login(self):
            logins.append(1)
            raise outcomes[min(len(logins), len(outcomes)) - 1]

    package = types.ModuleType("pyalarmdotcomajax")
    package.AlarmController = Controller
    exceptions = types.ModuleType("pyalarmdotcomajax.exceptions")
    exceptions.AuthenticationFailed = _AuthenticationFailed
    exceptions.OtpRequired = _OtpRequired
    monkeypatch.setitem(sys.modules, "pyalarmdotcomajax", package)
    monkeypatch.setitem(sys.modules, "pyalarmdotcomajax.exceptions", exceptions)
    client = AlarmComClient()
    client.set_credentials("user@example.com", "test-password")
    client._ensure_session = mock.AsyncMock()
    return client, outcomes, logins


def _read(client):
    """The error a background read raises."""
    with pytest.raises((AlarmComAuthError, AlarmComAPIError)) as error:
        asyncio.run(client._ensure_logged_in())
    return error.value


def test_alarm_com_reads_do_not_restart_a_login(alarm):
    client, outcomes, logins = alarm
    outcomes.append(_OtpRequired())
    for _ in range(3):
        _read(client)
    assert len(logins) == 1


@pytest.mark.parametrize(
    "failure, kind, longest",
    [
        (_AuthenticationFailed("bad password"), AlarmComAuthError, MAX_AUTH),
        (OSError("network down"), AlarmComAPIError, MAX_ERROR),
    ],
)
def test_alarm_com_backoff(alarm, failure, kind, longest):
    client, outcomes, logins = alarm
    outcomes.append(failure)
    first = _read(client)

    waiting = _read(client)
    assert len(logins) == 1
    assert type(first) is type(waiting) is kind
    assert str(failure) in str(waiting) and "trying again in 60s" in str(waiting)
    assert waiting.__cause__.__cause__ is failure

    client._retry_at = 0.0  # the wait has passed
    _read(client)
    assert len(logins) == 2

    with pytest.raises(kind):
        asyncio.run(client.login())  # asked for by the user, so no wait
    assert len(logins) == 3

    for _ in range(10):
        client._retry_at = 0.0
        _read(client)
    assert f"trying again in {longest}s" in str(_read(client))


def test_a_failed_login_after_a_code_request_does_not_stay_pending(alarm):
    client, outcomes, logins = alarm
    outcomes.extend([_OtpRequired(), OSError("network down")])
    _read(client)
    with pytest.raises(AlarmComAPIError):
        asyncio.run(client.login())

    assert "network down" in str(_read(client))
    client._retry_at = 0.0
    _read(client)
    assert len(logins) == 3
