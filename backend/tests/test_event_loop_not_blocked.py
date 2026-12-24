"""The API must keep answering while a device client, a scan or a database job is slow.

One blocking call inside an ``async def`` stops the event loop, and then no
request is answered at all until it returns.
"""

import asyncio
import inspect
import os
import sys
import threading
import time

import httpx
import pytest
from fastapi.routing import APIRoute

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import main  # noqa: E402
from db import Database  # noqa: E402
from middleware import auth as auth_middleware  # noqa: E402
from routes import chester as chester_routes  # noqa: E402
from routes import deco as deco_routes  # noqa: E402

BLOCK_SECONDS = 2.0
HEALTH_BUDGET_SECONDS = 0.5


class SlowDecoService:
    """Stands in for a device client stuck in a synchronous retry."""

    CACHE_TTL = 60
    _device_repo = None

    def get_wifi_config(self):
        time.sleep(BLOCK_SECONDS)
        return {}


class SlowChesterService:
    def get_router_status(self):
        time.sleep(BLOCK_SECONDS)
        return {}


class SlowDeviceService:
    def scan_and_update(self, subnet):
        time.sleep(BLOCK_SECONDS)
        return {}


async def _health_latency_during(path, method="GET"):
    """Seconds /api/health needs while `path` is being served."""
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        slow = asyncio.create_task(client.request(method, path))
        started = time.monotonic()
        await asyncio.sleep(0.2)  # let the slow handler start
        health = await client.get("/api/health")
        latency = time.monotonic() - started - 0.2
        response = await slow
    assert health.status_code == 200
    assert response.status_code == 200, response.text
    return latency


@pytest.mark.parametrize(
    "target, attribute, fake, method, path",
    [
        (
            deco_routes,
            "deco_service",
            SlowDecoService(),
            "GET",
            "/api/deco/wifi-config",
        ),
        (
            chester_routes,
            "chester_service",
            SlowChesterService(),
            "GET",
            "/api/chester/status",
        ),
        (main, "device_service", SlowDeviceService(), "POST", "/api/devices/scan-now"),
    ],
    ids=["deco", "chester", "scan-now"],
)
def test_health_answers_while_a_device_call_blocks(
    monkeypatch, target, attribute, fake, method, path
):
    monkeypatch.setattr(auth_middleware, "HOMESENTINEL_API_KEY", "")
    monkeypatch.setattr(target, attribute, fake)
    # ASGITransport skips startup, so this starts no scanners and no database.
    assert asyncio.run(_health_latency_during(path, method)) < HEALTH_BUDGET_SECONDS


# Route handlers that may stay `async def`: each one only awaits non-blocking work
# (or hands blocking work to a thread). A new handler belongs here only if that is
# true. A plain `def` handler needs no entry, FastAPI runs it in its thread pool.
ASYNC_HANDLERS = {
    ("main", "root"),
    ("main", "health"),  # on the loop on purpose: it must answer when the pool is busy
    ("main", "spa_catch_all"),
    ("routes.alarm_com", "login_alarm_com"),
    ("routes.alarm_com", "request_otp"),
    ("routes.alarm_com", "submit_otp"),
    ("routes.alarm_com", "get_all_devices"),
    ("routes.alarm_com", "get_partitions"),
    ("routes.alarm_com", "get_sensors"),
    ("routes.alarm_com", "get_locks"),
    ("routes.alarm_com", "get_lights"),
    ("routes.alarm_com", "get_thermostats"),
    ("routes.alarm_com", "get_cameras"),
    ("routes.alarm_com", "get_garage_doors"),
    ("routes.alarm_com", "get_water_sensors"),
    ("routes.deco", "rename_deco_client"),
    ("routes.deco", "update_wifi_config"),
    ("routes.deco", "get_client_node_map"),
    ("routes.deco", "set_client_mesh"),
    ("routes.chester", "set_static_ip"),
    ("routes.local_services", "list_local_services"),
    ("routes.local_services", "list_local_service_events"),
    ("routes.local_services", "list_local_service_traffic"),
    ("routes.local_services", "restart_local_service"),
    ("routes.local_services", "stop_local_service"),
    ("routes.speedtest", "run_speedtest"),
    ("routes.speedtest", "generate_insights"),
    ("routes.sse", "sse_events"),
    ("routes.sse", "sse_token"),
}


def test_no_new_async_route_handler_without_review():
    # main.app.routes keeps included routers nested, so read each route module too.
    routes = list(main.app.routes)
    for name, module in sys.modules.items():
        if name.startswith("routes.") and hasattr(module, "router"):
            routes += module.router.routes
    found = {
        (route.endpoint.__module__, route.endpoint.__name__)
        for route in routes
        if isinstance(route, APIRoute) and inspect.iscoroutinefunction(route.endpoint)
    }
    assert ASYNC_HANDLERS - found == set(), "entries whose handler was not found"
    unreviewed = sorted(found - ASYNC_HANDLERS)
    assert unreviewed == [], (
        "async handlers run on the event loop; use plain def, or asyncio.to_thread "
        "and add the handler to ASYNC_HANDLERS"
    )


async def _longest_stall_during(coroutine):
    """Run `coroutine` and return the longest pause seen by a 20 ms ticker."""
    longest = 0.0

    async def ticker():
        nonlocal longest
        previous = time.monotonic()
        while True:
            await asyncio.sleep(0.02)
            now = time.monotonic()
            longest = max(longest, now - previous)
            previous = now

    tick = asyncio.create_task(ticker())
    await asyncio.sleep(0.05)
    await coroutine
    await asyncio.sleep(0.05)
    tick.cancel()
    return longest


def test_hiboost_scheduler_polls_off_the_loop():
    from services.hiboost_scheduler import HiBoostScheduler

    polled = threading.Event()

    class SlowService:
        def get_device_list(self):
            time.sleep(1.0)
            polled.set()
            return []

    async def one_poll():
        scheduler = HiBoostScheduler(SlowService(), db=None, interval=60)
        scheduler.initial_delay = 0
        await scheduler.start()
        while not polled.is_set():
            await asyncio.sleep(0.02)
        await scheduler.stop()

    assert asyncio.run(_longest_stall_during(one_poll())) < HEALTH_BUDGET_SECONDS


def test_retention_cleanup_runs_off_the_loop(tmp_path):
    from services.retention_scheduler import RetentionScheduler

    scheduler = RetentionScheduler(Database(str(tmp_path / "r.db")))

    def slow_cleanup(days):
        time.sleep(1.0)
        return {"events": {}, "alerts": {}}

    scheduler.cleanup_service.cleanup_all = slow_cleanup
    assert (
        asyncio.run(_longest_stall_during(scheduler._cleanup_task()))
        < HEALTH_BUDGET_SECONDS
    )


@pytest.mark.parametrize("method", ["get_connection", "write_connection"])
def test_only_one_thread_at_a_time_uses_the_shared_sqlite_connection(tmp_path, method):
    db = Database(str(tmp_path / "shared.db"))
    entered = threading.Event()

    def other_thread():
        with db.get_connection():
            entered.set()

    thread = threading.Thread(target=other_thread, daemon=True)
    with getattr(db, method)():
        thread.start()
        assert not entered.wait(0.3)
    assert entered.wait(5)
    thread.join()


def test_a_thread_may_nest_database_blocks(tmp_path):
    db = Database(str(tmp_path / "nested.db"))
    done = threading.Event()

    def nested():
        with db.write_connection(), db.get_connection(), db.get_connection():
            done.set()

    threading.Thread(target=nested, daemon=True).start()
    assert done.wait(5)


def _max_overlap(call, threads=4):
    """Run `call(enter)` in several threads; `enter` marks time spent inside the client."""
    active, peak, lock = [0], [0], threading.Lock()

    def enter():
        with lock:
            active[0] += 1
            peak[0] = max(peak[0], active[0])
        time.sleep(0.05)
        with lock:
            active[0] -= 1

    workers = [threading.Thread(target=call, args=(enter,)) for _ in range(threads)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    return peak[0]


class _Response:
    status_code = 200

    def __init__(self, body):
        self._body = body
        self.headers = {}
        self.text = ""

    def json(self):
        return self._body


def test_chester_client_serializes_concurrent_calls():
    from services.chester_client import ChesterClient

    client = ChesterClient(password="x")
    client._session_id = "sid"
    client._needs_login = lambda: False

    def call(enter):
        def post(*args, **kwargs):
            enter()
            return _Response({"errcode": 0, "result": {}})

        client._session.post = post
        client.api_call("system", "get_info")

    assert _max_overlap(call) == 1


def test_hiboost_client_serializes_concurrent_calls():
    from services.hiboost_client import HiBoostClient

    client = HiBoostClient(account="a", password="b")
    client._token = "t"
    client._needs_login = lambda: False

    def call(enter):
        def get(*args, **kwargs):
            enter()
            return _Response({"code": 200, "data": {}})

        client._session.get = get
        client.get_dashboard()

    assert _max_overlap(call) == 1


def test_deco_local_requests_are_serialized():
    from services.deco_client import DecoClient

    client = DecoClient(use_cloud=False, verify_ssl=False)
    client._local_logged, client._stok = True, "stok"

    class Crypto:
        def aes_encrypt(self, data):
            return data

        def get_signature(self, *args):
            return "sig"

    client._encryption = Crypto()

    def call(enter):
        def post(*args, **kwargs):
            enter()
            return _Response({"result": {}})

        client._http_session.post = post
        client._local_encrypted_request("admin/device?form=device_list", "{}")

    assert _max_overlap(call) == 1


def test_two_scans_never_run_at_the_same_time(tmp_path):
    from services.device_scanner import NetworkDeviceService

    database = Database(str(tmp_path / "scan.db"))
    database.run_migrations()
    service = NetworkDeviceService(database)

    def call(enter):
        def scan_subnet(subnet):
            enter()
            return []

        service.arp_scanner.scan_subnet = scan_subnet
        service.dhcp_parser.parse_dhcp_leases = lambda: []
        service.scan_and_update("192.0.2.0/24")

    assert _max_overlap(call) == 1
