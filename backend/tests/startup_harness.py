"""Run main.startup_event() on a temporary database with every device integration faked."""

import asyncio
from contextlib import contextmanager
from unittest.mock import AsyncMock, MagicMock

import main
import services.hiboost_client
import services.hiboost_scheduler
from db import Database
from routes import (
    alarm_com,
    chester,
    deco,
    events,
    hiboost,
    local_services,
    settings,
    speedtest,
)

ROUTE_GLOBALS = {
    alarm_com: ("alarm_com_client", "db"),
    chester: ("chester_client", "chester_service", "device_repo"),
    deco: ("deco_service", "correlation_service"),
    events: ("_event_service", "_device_repo", "_db"),
    hiboost: ("hiboost_client", "hiboost_service", "_db"),
    local_services: ("local_service_monitor",),
    settings: ("db", "deco_client", "chester_client", "hiboost_client"),
    speedtest: ("speedtest_service", "speedtest_scheduler"),
}


def _component():
    """A stand-in whose start/stop are awaitable and which never touches the network."""
    fake = MagicMock()
    fake.start = AsyncMock()
    fake.stop = AsyncMock()
    return fake


@contextmanager
def started_app(monkeypatch, db_path):
    """Yield the fakes after startup; shut down on exit and restore every module global."""
    for module, names in ROUTE_GLOBALS.items():
        for name in names:
            if hasattr(module, name):
                monkeypatch.setattr(module, name, None)
    for name, value in list(vars(main).items()):
        if name.endswith(
            (
                "_instance",
                "_client",
                "_service",
                "_scheduler",
                "_manager",
                "_repo",
                "_task",
                "_monitor",
            )
        ) and not callable(value):
            monkeypatch.setattr(main, name, None)
    monkeypatch.setattr(main, "db", None)

    fakes = {
        "hiboost_client_class": MagicMock(return_value=_component()),
        "hiboost_scheduler_class": MagicMock(return_value=_component()),
    }
    monkeypatch.setattr(
        services.hiboost_client, "HiBoostClient", fakes["hiboost_client_class"]
    )
    monkeypatch.setattr(
        services.hiboost_scheduler, "HiBoostScheduler", fakes["hiboost_scheduler_class"]
    )
    monkeypatch.setattr(main, "Database", lambda: Database(str(db_path)))
    for name in (
        "PollingServiceManager",
        "SpeedTestScheduler",
        "RetentionScheduler",
        "DecoClient",
        "ChesterClient",
        "LocalServiceMonitor",
    ):
        monkeypatch.setattr(main, name, MagicMock(return_value=_component()))
    alarm_client = _component()
    alarm_client.close = AsyncMock()
    monkeypatch.setattr(main, "AlarmComClient", MagicMock(return_value=alarm_client))
    for env in ("HIBOOST_ACCOUNT", "HIBOOST_PASSWORD"):
        monkeypatch.delenv(env, raising=False)

    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(main.startup_event())
        yield fakes
        loop.run_until_complete(main.shutdown_event())
    finally:
        loop.close()
