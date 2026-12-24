"""The Alexa integration and the alarm and lock commands are gone; what they shared still works."""

import sqlite3
from pathlib import Path
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

import main
from db import Database
from routes import deco
from services.alarm_com_client import AlarmComClient
from tests.startup_harness import started_app

BACKEND = Path(__file__).resolve().parent.parent
CLEANUP = "019_delete_alexa_credentials.sql"
ALEXA_KEYS = (
    "alexa_credentials",
    "alexa_tokens",
    "alexa_cookies",
    "alexa_oauth_config",
)


def _paths():
    return main.app.openapi()["paths"]


def test_no_alexa_or_account_linking_routes():
    leftover = [p for p in _paths() if "alexa" in p or p.startswith("/oauth")]
    assert leftover == []


def test_alarm_com_is_read_only():
    paths = _paths()
    assert [
        p for p in paths if p.startswith("/api/alarm-com/") and p.endswith("/command")
    ] == []
    for read in ("status", "devices", "partitions", "sensors", "locks"):
        assert "get" in paths[f"/api/alarm-com/{read}"]
    for command in ("arm_away", "arm_stay", "disarm", "lock", "unlock"):
        assert not hasattr(AlarmComClient, command)


def _migrated(tmp_path):
    database = Database(str(tmp_path / "cleanup.db"))
    database.run_migrations()
    return database


def test_cleanup_migration_deletes_saved_alexa_credentials_only(tmp_path):
    database = _migrated(tmp_path)
    with database.get_connection() as conn:
        for key in ALEXA_KEYS + ("deco_credentials", "hiboost_credentials"):
            conn.execute(
                "INSERT OR REPLACE INTO app_settings (key, value) VALUES (?, 'x')",
                (key,),
            )
        conn.execute(
            "INSERT INTO network_devices (device_id, mac_address, friendly_name) "
            "VALUES ('d1', '00:11:22:33:44:55', 'Lamp')"
        )
        conn.execute(
            "INSERT INTO alexa_devices (endpoint_id, friendly_name) VALUES ('e1', 'Lamp')"
        )
        # Put the database back to how an existing install looks before this upgrade.
        conn.execute("DELETE FROM migrations WHERE name = ?", (CLEANUP,))
        conn.commit()

    database.run_migrations()

    with database.get_connection() as conn:
        keys = {row[0] for row in conn.execute("SELECT key FROM app_settings")}
        assert keys.isdisjoint(ALEXA_KEYS)
        assert {"deco_credentials", "hiboost_credentials"} <= keys
        assert (
            conn.execute("SELECT friendly_name FROM network_devices").fetchone()[0]
            == "Lamp"
        )
        assert conn.execute("SELECT COUNT(*) FROM alexa_devices").fetchone()[0] == 1
    database.close()


def test_cleanup_migration_is_safe_on_an_empty_database_and_run_twice(tmp_path):
    database = _migrated(tmp_path)
    sql = (BACKEND / "migrations" / CLEANUP).read_text()
    with database.get_connection() as conn:
        conn.executescript(sql)
        conn.executescript(sql)
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM migrations WHERE name = ?", (CLEANUP,)
            ).fetchone()[0]
            == 1
        )
    database.close()


def test_deco_name_import_still_saves_after_startup(monkeypatch, tmp_path):
    """The correlation service writes Deco names through its database handle."""
    db_path = tmp_path / "startup.db"
    with started_app(monkeypatch, db_path):
        with main.db.get_connection() as conn:
            conn.execute(
                "INSERT INTO network_devices (device_id, mac_address) VALUES ('d1', '00:11:22:33:44:55')"
            )
            conn.commit()
        service = MagicMock()
        service.deco_client.get_client_list_local.return_value = [
            {"name": "Lamp", "mac": "00-11-22-33-44-55"}
        ]
        monkeypatch.setattr(deco, "deco_service", service)

        response = TestClient(main.app).post("/api/deco/import-client-names")

        assert response.json()["imported"] == 1

    row = (
        sqlite3.connect(db_path)
        .execute("SELECT friendly_name, deco_name FROM network_devices")
        .fetchone()
    )
    assert tuple(row) == ("Lamp", "Lamp")
