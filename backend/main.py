#!/usr/bin/env python3
"""
HomeSentinel Backend - FastAPI Application
Main entry point for the backend server
"""

from fastapi import FastAPI, HTTPException, Request, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from fastapi.exception_handlers import http_exception_handler
from starlette.exceptions import HTTPException as StarletteHTTPException
import uvicorn
import os
import signal
import sys
import logging
from datetime import datetime, timezone
from typing import Optional
import asyncio
from pathlib import Path

# Setup logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Import database and services
from paths import state_path
from ui_port import bind_ui_socket, serve_with_ui_port
from db import Database, NetworkDeviceRepository, DeviceGroupRepository, DeviceGroupMemberRepository, DeviceEventRepository, DeviceAlertRepository
from services import NetworkDeviceService, DeviceSearchService, EventService, availability
from services.polling_service import PollingServiceManager
from services.oui_service import OUIService
from services.deco_service import DecoService
from services.deco_client import DecoClient
from services.correlation_service import CorrelationService
from routes import deco as deco_routes
from routes import settings as settings_routes
from routes import alexa as alexa_routes
from routes import chester as chester_routes
from routes import oauth as oauth_routes
from routes import alarm_com as alarm_com_routes
from routes import speedtest as speedtest_routes
from routes import digest as digest_routes
from routes import health as health_routes
from routes import sse as sse_routes  # 2026-03-12: SSE push-based device updates
from routes import events as events_routes  # Event and alert API endpoints
from routes import hiboost as hiboost_routes
from routes import local_services as local_services_routes
from services.alarm_com_client import AlarmComClient
from services.speedtest_service import SpeedTestService
from services.speedtest_scheduler import SpeedTestScheduler
from services.digest_service import DigestService
from services.health_service import NetworkHealthService
from services.alexa_client import AlexaClient
from services.alexa_service import AlexaService
from services.chester_client import ChesterClient
from services.chester_network import ChesterNetworkSource
from services.chester_service import ChesterService
from services.retention_scheduler import RetentionScheduler
from services.local_service_monitor import LocalServiceMonitor, DEFAULT_CONFIGS
import uuid
from pydantic import BaseModel

app = FastAPI(
    title="HomeSentinel API",
    description="Home Network Monitor & Device Management Platform",
    version="1.0.0"
)

# 2026-03-12: API key auth middleware — checks X-API-Key header on /api/* if configured.
# Add this BEFORE CORSMiddleware so CORS ends up "last added" and runs first (correctly
# handling OPTIONS preflight without auth blocking it).
from middleware.auth import APIKeyAuthMiddleware
from middleware import auth as auth_middleware_module
app.add_middleware(APIKeyAuthMiddleware)

# 2026-03-12: CORS — default to localhost only. Wildcard "*" is dangerous because it allows
# any website to make authenticated cross-origin requests to this API, potentially leaking
# device data or triggering actions. Override via CORS_ORIGINS env var if needed.
ALLOWED_ORIGINS = os.getenv("CORS_ORIGINS", "http://localhost:2026,https://localhost:8443").split(",")
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    # Lets a cross-origin dashboard (CORS_ORIGINS + VITE_API_URL) tell auth 401s apart.
    expose_headers=[auth_middleware_module.AUTH_REQUIRED_HEADER],
)

# 2026-03-11: Serve React production build from FastAPI
# After running: cd frontend && npm run build
# The build/ folder is served as static files, so the entire app
# runs on a single port (8443) — works identically via LAN or ZeroTier.
_BACKEND_DIR = Path(__file__).resolve().parent
_FRONTEND_BUILD = _BACKEND_DIR.parent / "frontend" / "build"

if (_FRONTEND_BUILD / "static").is_dir():
    # CRA build layout: build/static/
    app.mount("/static", StaticFiles(directory=str(_FRONTEND_BUILD / "static")), name="static")
    logger.info(f"Serving CRA build from {_FRONTEND_BUILD}")
elif (_FRONTEND_BUILD / "assets").is_dir():
    # Vite build layout: build/assets/
    app.mount("/assets", StaticFiles(directory=str(_FRONTEND_BUILD / "assets")), name="static")
    logger.info(f"Serving Vite build from {_FRONTEND_BUILD}")

# Which client's address decides whether an API area is reachable.
_INTEGRATIONS = (
    ("/api/deco/", "Deco", lambda: getattr(getattr(deco_routes.deco_service, "deco_client", None), "active_endpoint", None)),
    ("/api/chester/", "Chester", lambda: getattr(chester_routes.chester_client, "base_url", None)),
    ("/api/hiboost/", "HiBoost", lambda: getattr(hiboost_routes.hiboost_client, "api_url", None)),
)


@app.exception_handler(StarletteHTTPException)
async def report_unavailable_integration(request: Request, exc: StarletteHTTPException):
    """Turn a failure from a cooling-down integration into 503 "... is unavailable"."""
    if exc.status_code in (500, 502):
        for prefix, name, url in _INTEGRATIONS:
            if request.url.path.startswith(prefix) and (address := url()):
                state = availability.status(address)
                if not state["available"]:
                    exc = StarletteHTTPException(
                        status_code=503,
                        detail=f"{name} is unavailable",
                        headers={"Retry-After": str(state["retry_after_seconds"])},
                    )
    return await http_exception_handler(request, exc)


# Include routes
app.include_router(deco_routes.router)
app.include_router(settings_routes.router)
app.include_router(alexa_routes.router)
app.include_router(chester_routes.router)
app.include_router(oauth_routes.router)
app.include_router(alarm_com_routes.router)
app.include_router(speedtest_routes.router)
app.include_router(digest_routes.router)
app.include_router(health_routes.router)
app.include_router(sse_routes.router)  # 2026-03-12: SSE push-based device updates
app.include_router(events_routes.router)  # Event and alert API endpoints
app.include_router(hiboost_routes.router)
app.include_router(local_services_routes.router)

# Pydantic models
class DeviceUpdate(BaseModel):
    friendly_name: str = None
    device_type: str = None
    notes: str = None
    preferred_deco_node: Optional[str] = "UNSET"  # 2026-03-11: None=auto, MAC=pinned, "UNSET"=not provided


class DeviceGroupCreate(BaseModel):
    name: str
    color: str = '#3498db'


class DeviceGroupUpdate(BaseModel):
    name: str = None
    color: str = None


class DeviceGroupMemberAdd(BaseModel):
    device_id: str


class EventFilter(BaseModel):
    device_id: Optional[str] = None
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    event_type: Optional[str] = None
    limit: int = 100
    offset: int = 0


class AlertDismiss(BaseModel):
    reason: Optional[str] = None


# Global database and service instances
db = None
device_service = None
search_service = None
event_service = None
polling_manager = None
group_repo = None
member_repo = None
event_repo = None
alert_repo = None
oui_service = None
deco_service = None
deco_client = None
correlation_service = None
device_repo = None
alexa_client_instance = None
alexa_service_instance = None
chester_client = None
chester_service = None
alarm_com_client_instance = None
hiboost_client_instance = None
hiboost_service_instance = None
hiboost_scheduler = None
speedtest_service = None
speedtest_scheduler = None
retention_scheduler = None  # 2026-03-14: Retention cleanup scheduler
oauth_cleanup_task = None  # Background sweep for expired OAuth codes/tokens
local_service_monitor = None
local_service_monitor_task = None


async def _sample_local_services():
    """Persist local service health without blocking API request handling."""
    interval = max(10, int(os.getenv("LOCAL_SERVICE_POLL_INTERVAL_SECONDS", "30")))
    while True:
        try:
            await asyncio.to_thread(local_service_monitor.snapshot)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Local service sampling failed: %s", exc)
        await asyncio.sleep(interval)


@app.on_event("startup")
async def startup_event():
    """Initialize database and services on startup"""
    global db, device_service, search_service, event_service, polling_manager, group_repo, member_repo, event_repo, alert_repo, oui_service, deco_service, deco_client, correlation_service, device_repo, alexa_client_instance, alexa_service_instance, chester_client, chester_service, alarm_com_client_instance, hiboost_client_instance, hiboost_service_instance, hiboost_scheduler, speedtest_service, speedtest_scheduler, retention_scheduler, local_service_monitor, local_service_monitor_task

    logger.info("Starting HomeSentinel Backend...")

    # Initialize database
    db = Database()
    db.run_migrations()
    logger.info("Database initialized and migrations applied")

    control_script = str(_BACKEND_DIR.parent / "scripts" / "control-macos-service.sh")
    service_configs = []
    for config in DEFAULT_CONFIGS:
        configured = dict(config)
        service_name = "frontend" if configured["port"] == 2026 else "backend"
        configured["restart_argv"] = [control_script, service_name, "restart"]
        configured["stop_argv"] = [control_script, service_name, "stop"]
        service_configs.append(configured)
    local_service_monitor = LocalServiceMonitor(db, configs=service_configs)
    local_services_routes.set_local_service_monitor(local_service_monitor)
    local_service_monitor_task = asyncio.create_task(_sample_local_services())
    logger.info("Local service observability initialized")

    # Initialize OUI service
    oui_service = OUIService()
    logger.info(f"OUI service initialized with {oui_service.get_database_size()} entries")

    # Initialize device service
    device_service = NetworkDeviceService(db)
    logger.info("Device service initialized")

    # Initialize search service
    search_service = DeviceSearchService(db)
    logger.info("Search service initialized")

    # Initialize group repositories
    group_repo = DeviceGroupRepository(db)
    member_repo = DeviceGroupMemberRepository(db)
    logger.info("Device group repositories initialized")

    # Initialize event service and repositories
    event_service = EventService(db)
    event_repo = DeviceEventRepository(db)
    alert_repo = DeviceAlertRepository(db)
    logger.info("Event service and repositories initialized")

    # 2026-03-14: Wire event service into device scanner for event recording
    device_service.set_event_service(event_service)
    logger.info("Event service linked to device scanner for state transition detection")

    # Initialize event routes with service and device repo
    events_routes.set_event_service(event_service)
    events_routes.set_device_repo(device_repo or NetworkDeviceRepository(db))
    events_routes.set_db(db)
    logger.info("Event routes configured with services")

    # Initialize settings routes
    settings_routes.set_db(db)

    # Initialize Deco client and service
    try:
        deco_client = DecoClient()
        deco_service = DecoService(deco_client=deco_client)
        deco_routes.set_deco_service(deco_service)
        settings_routes.set_deco_client(deco_client)
        # Load saved credentials from database
        settings_routes.load_deco_credentials_on_startup()
        logger.info("Deco service initialized and routes configured")
        # 2026-03-09: Wire Deco client into device scanner for online status supplement.
        # If either ARP scan or Deco client list says a device is on, it shows as online.
        if device_service:
            device_service.set_deco_client(deco_client)
            logger.info("Deco client linked to device scanner for online status merging")
    except Exception as e:
        logger.warning(f"Failed to initialize Deco service: {e}")

    # Initialize Chester client and service
    try:
        chester_client = ChesterClient()
        chester_service = ChesterService(chester_client)
        chester_routes.set_chester_client(chester_client)
        chester_routes.set_chester_service(chester_service)
        settings_routes.set_chester_client(chester_client)
        settings_routes.load_chester_credentials_on_startup()
        logger.info("Chester service initialized and routes configured")
        # 2026-10-13: The router's neighbor table and reservations are the source of
        # truth for device IPs and presence; each scan reads them over SSH.
        if device_service:
            device_service.set_network_source(ChesterNetworkSource(runner=chester_client.ssh_exec))
            logger.info("Chester network source linked to device scanner")
    except Exception as e:
        logger.warning(f"Failed to initialize Chester service: {e}")

    # Initialize correlation service
    try:
        device_repo = NetworkDeviceRepository(db)
        correlation_service = CorrelationService(deco_service, device_repo)
        deco_routes.set_correlation_service(correlation_service)
        # 2026-03-10: Now that device_repo exists, wire it into deco_service for status sync
        if deco_service:
            deco_service.set_device_repo(device_repo)
        # 2026-05-11: Chester static-IP route needs device_repo to persist toggle state
        chester_routes.set_device_repo(device_repo)
        logger.info("Correlation service initialized and routes configured")
    except Exception as e:
        logger.warning(f"Failed to initialize correlation service: {e}")

    # Initialize Alexa client and service
    try:
        alexa_client_instance = AlexaClient()
        alexa_service_instance = AlexaService(alexa_client_instance, db)
        alexa_routes.set_alexa_client(alexa_client_instance)
        alexa_routes.set_alexa_service(alexa_service_instance)
        alexa_routes.set_db(db)
        alexa_routes.set_deco_service(deco_service)
        alexa_routes.set_deco_client(deco_client)
        alexa_routes.set_chester_service(chester_service)
        alexa_routes.set_chester_client(chester_client)
        alexa_routes.load_alexa_credentials_on_startup()
        logger.info("Alexa service initialized and routes configured")

        # Update correlation service with Alexa integration
        if correlation_service:
            correlation_service.alexa_service = alexa_service_instance
            correlation_service.db = db
            logger.info("Correlation service updated with Alexa integration")
    except Exception as e:
        logger.warning(f"Failed to initialize Alexa service: {e}")

    # Initialize Alarm.com client
    try:
        alarm_com_client_instance = AlarmComClient()
        alarm_com_routes.set_alarm_com_client(alarm_com_client_instance)
        alarm_com_routes.set_db(db)
        alarm_com_routes.load_alarm_com_credentials_on_startup()
        logger.info("Alarm.com client initialized and routes configured")
    except Exception as e:
        logger.warning(f"Failed to initialize Alarm.com client: {e}")

    # Initialize HiBoost Signal Booster client and service
    try:
        from services.hiboost_client import HiBoostClient
        from services.hiboost_service import HiBoostService
        from services.hiboost_scheduler import HiBoostScheduler
        hiboost_client_instance = HiBoostClient()
        hiboost_service_instance = HiBoostService(hiboost_client_instance)
        hiboost_routes.set_hiboost_client(hiboost_client_instance)
        hiboost_routes.set_hiboost_service(hiboost_service_instance)
        hiboost_routes.set_db(db)
        settings_routes.set_hiboost_client(hiboost_client_instance)
        settings_routes.load_hiboost_credentials_on_startup()
        hiboost_interval = int(os.getenv("HIBOOST_POLL_INTERVAL", "300"))
        hiboost_scheduler = HiBoostScheduler(hiboost_service_instance, db, hiboost_interval)
        logger.info(f"HiBoost service initialized (poll interval: {hiboost_interval}s)")
    except Exception as e:
        logger.warning(f"Failed to initialize HiBoost service: {e}")

    # 2026-03-11: Initialize speed test service and 30-min scheduler
    try:
        speedtest_service = SpeedTestService(
            db=db,
            chester_service=chester_service,
            chester_client=chester_client,
        )
        speedtest_interval = int(os.getenv("SPEEDTEST_INTERVAL_SECONDS", "1800"))
        speedtest_scheduler = SpeedTestScheduler(speedtest_service, speedtest_interval)
        speedtest_routes.set_speedtest_service(speedtest_service)
        speedtest_routes.set_speedtest_scheduler(speedtest_scheduler)
        logger.info(f"Speed test service initialized (interval: {speedtest_interval}s)")
    except Exception as e:
        logger.warning(f"Failed to initialize speed test service: {e}")

    # 2026-03-12: Initialize digest and health services
    try:
        _digest_service = DigestService(db=db)
        digest_routes.set_digest_service(_digest_service)
        logger.info("Digest service initialized")
    except Exception as e:
        logger.warning(f"Failed to initialize digest service: {e}")

    try:
        _health_service = NetworkHealthService(db=db)
        health_routes.set_health_service(_health_service)
        logger.info("Health score service initialized")
    except Exception as e:
        logger.warning(f"Failed to initialize health service: {e}")

    # Initialize polling service
    polling_manager = PollingServiceManager()
    polling_interval = int(os.getenv("POLLING_INTERVAL_SECONDS", "60"))
    subnet = os.getenv("NETWORK_SUBNET", "192.168.12.0/24")
    polling_manager.initialize(device_service, polling_interval, subnet)
    logger.info(f"Polling service initialized (interval: {polling_interval}s, subnet: {subnet})")

    # Start background polling
    try:
        await polling_manager.start()
        logger.info("Background polling started")
    except Exception as e:
        logger.error(f"Failed to start polling: {e}")

    # 2026-03-11: Start background speed test scheduler (30-min interval)
    if speedtest_scheduler:
        try:
            await speedtest_scheduler.start()
            logger.info("Speed test scheduler started")
        except Exception as e:
            logger.error(f"Failed to start speed test scheduler: {e}")

    # Start HiBoost RF polling scheduler
    if hiboost_scheduler:
        try:
            await hiboost_scheduler.start()
            logger.info("HiBoost scheduler started")
        except Exception as e:
            logger.error(f"Failed to start HiBoost scheduler: {e}")

    # 2026-03-14: Start retention cleanup scheduler (daily at 2 AM)
    retention_days = int(os.getenv("RETENTION_DAYS", "90"))
    retention_cleanup_hour = int(os.getenv("RETENTION_CLEANUP_HOUR", "2"))
    retention_scheduler = RetentionScheduler(db, retention_days=retention_days, cleanup_hour=retention_cleanup_hour)
    try:
        await retention_scheduler.start()
        logger.info(f"Retention scheduler started (daily cleanup at {retention_cleanup_hour:02d}:00, retention: {retention_days} days)")
    except Exception as e:
        logger.error(f"Failed to start retention scheduler: {e}")

    # Start OAuth in-memory store expiry sweep
    global oauth_cleanup_task
    oauth_cleanup_task = oauth_routes.start_oauth_cleanup_task()


@app.on_event("shutdown")
async def shutdown_event():
    """Cleanup on shutdown"""

    logger.info("Shutting down HomeSentinel Backend...")

    if local_service_monitor_task and not local_service_monitor_task.done():
        local_service_monitor_task.cancel()
        try:
            await local_service_monitor_task
        except asyncio.CancelledError:
            pass

    # Cancel OAuth cleanup background task
    if oauth_cleanup_task and not oauth_cleanup_task.done():
        oauth_cleanup_task.cancel()
        try:
            await oauth_cleanup_task
        except asyncio.CancelledError:
            pass

    # Stop retention scheduler
    if retention_scheduler:
        await retention_scheduler.stop()
        logger.info("Retention scheduler stopped")

    # Stop speed test scheduler
    if speedtest_scheduler:
        await speedtest_scheduler.stop()
        logger.info("Speed test scheduler stopped")

    # Stop polling
    if polling_manager:
        await polling_manager.stop()
        logger.info("Polling service stopped")

    # Close Deco client
    if deco_client:
        await asyncio.to_thread(deco_client.close)
        logger.info("Deco client closed")

    # Close Chester client
    if chester_client:
        await asyncio.to_thread(chester_client.close)
        logger.info("Chester client closed")

    # Close Alexa client
    if alexa_client_instance:
        await asyncio.to_thread(alexa_client_instance.close)
        logger.info("Alexa client closed")

    # Close Alarm.com client
    if alarm_com_client_instance:
        await alarm_com_client_instance.close()
        logger.info("Alarm.com client closed")

    # Stop HiBoost scheduler
    if hiboost_scheduler:
        await hiboost_scheduler.stop()
        logger.info("HiBoost scheduler stopped")

    # Close HiBoost client
    if hiboost_client_instance:
        await asyncio.to_thread(hiboost_client_instance.close)
        logger.info("HiBoost client closed")

    # Close database
    if db:
        db.close()
        logger.info("Database closed")


@app.get("/")
async def root():
    """Serve React app or health check JSON."""
    if _FRONTEND_BUILD.is_dir():
        return FileResponse(str(_FRONTEND_BUILD / "index.html"))
    return {
        "status": "ok",
        "message": "HomeSentinel API is running",
        "version": "1.0.0"
    }


@app.get("/api/health")
async def health():
    """Health check endpoint"""
    db_status = "connected" if db else "disconnected"
    return {
        "status": "healthy",
        "service": "HomeSentinel Backend",
        "database": db_status
    }


@app.get("/api/devices")
def get_devices():
    """Get list of discovered devices"""
    if device_service is None:
        raise HTTPException(status_code=500, detail="Device service not initialized")

    devices = device_service.list_devices()
    return {
        "devices": devices,
        "total": len(devices),
        "timestamp": datetime.now(timezone.utc).isoformat()
    }


@app.get("/api/devices/online")
def get_online_devices():
    """Get list of online devices"""
    if device_service is None:
        raise HTTPException(status_code=500, detail="Device service not initialized")

    devices = device_service.list_online_devices()
    return {
        "devices": devices,
        "total": len(devices),
        "status_filter": "online"
    }


@app.get("/api/devices/offline")
def get_offline_devices():
    """Get list of offline devices"""
    if device_service is None:
        raise HTTPException(status_code=500, detail="Device service not initialized")

    devices = device_service.list_offline_devices()
    return {
        "devices": devices,
        "total": len(devices),
        "status_filter": "offline"
    }


@app.get("/api/devices/search")
def search_devices(q: str = "", status: Optional[str] = None):
    """
    Search for devices across multiple fields.

    Query string 'q' searches:
    - MAC address (prefix match)
    - IP address (substring match)
    - Hostname (contains match)
    - Friendly name (contains match)
    - Vendor name (contains match)

    Optional 'status' filter: 'online' or 'offline'

    Returns devices matching the query, sorted by last_seen.
    """
    if search_service is None:
        raise HTTPException(status_code=500, detail="Search service not initialized")

    if not q or not q.strip():
        raise HTTPException(status_code=400, detail="Query parameter 'q' is required and cannot be empty")

    try:
        devices = search_service.search(q, status)
        return {
            "query": q,
            "status_filter": status,
            "devices": devices,
            "total": len(devices),
            "timestamp": datetime.now(timezone.utc).isoformat()
        }
    except Exception as e:
        logger.error(f"Search failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# 2026-03-12: Home network detection + auto-scan control
@app.get("/api/network/home-status")
def get_home_status():
    """Check if server is on the home network and return auto-scan state."""
    from services.polling_service import check_home_network
    status = check_home_network()
    poller_status = polling_manager.get_status()
    return {
        **status,
        "auto_scan_paused": poller_status.get("auto_scan_paused", False),
        "auto_scan_active": status["is_home"] and not poller_status.get("auto_scan_paused", False),
    }


@app.post("/api/network/auto-scan")
def toggle_auto_scan(enabled: bool):
    """Toggle auto-scan on/off. When off, background scans are paused."""
    poller = polling_manager.get_poller()
    if poller is None:
        raise HTTPException(status_code=500, detail="Polling service not initialized")
    poller.auto_scan_paused = not enabled
    return {"auto_scan_paused": poller.auto_scan_paused, "enabled": enabled}


@app.get("/api/config/polling")
def get_polling_config():
    """Get polling configuration"""
    if device_service is None:
        raise HTTPException(status_code=500, detail="Device service not initialized")

    config = device_service.get_polling_config()
    status = polling_manager.get_status()

    return {
        "interval": config.get('polling_interval_seconds', 60),
        "last_scan": config.get('last_scan_timestamp'),
        "polling_status": status
    }


@app.post("/api/config/polling")
def update_polling_config(interval: int):
    """Update polling interval"""
    if device_service is None:
        raise HTTPException(status_code=500, detail="Device service not initialized")

    try:
        config = device_service.set_polling_interval(interval)
        polling_manager.set_interval(interval)
        return {
            "success": True,
            "interval": config.get('polling_interval_seconds'),
            "message": f"Polling interval updated to {interval} seconds"
        }
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/devices/scan-now")
def trigger_manual_scan():
    """Manually trigger a network scan"""
    if device_service is None:
        raise HTTPException(status_code=500, detail="Device service not initialized")

    try:
        subnet = os.getenv("NETWORK_SUBNET", "192.168.12.0/24")
        result = device_service.scan_and_update(subnet)
        return {
            "success": True,
            "devices_found": result.get('devices_found', 0),
            "devices_added": result.get('devices_added', 0),
            "devices_updated": result.get('devices_updated', 0),
            "devices_offline": result.get('devices_offline', 0),
            "timestamp": result.get('timestamp'),
            "scan_time_seconds": result.get('scan_time_seconds', 0)
        }
    except Exception as e:
        logger.error(f"Manual scan failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# Device metadata endpoints
@app.get("/api/devices/{device_id}")
def get_device_details(device_id: str):
    """Get full device details including vendor information"""
    if device_service is None:
        raise HTTPException(status_code=500, detail="Device service not initialized")

    device = device_service.get_device(device_id)
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")

    return device


# 2026-03-12: Device presence history for timeline heatmap
@app.get("/api/devices/{device_id}/presence-history")
def get_device_presence_history(device_id: str, days: int = 7):
    """Get per-day presence history for a device (hourly online/offline)."""
    if event_service is None:
        raise HTTPException(status_code=500, detail="Event service not initialized")

    try:
        return event_service.get_presence_history(device_id, days=days)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.put("/api/devices/{device_id}")
def update_device(device_id: str, updates: DeviceUpdate):
    """Update device metadata"""
    if device_service is None:
        raise HTTPException(status_code=500, detail="Device service not initialized")

    try:
        device = device_service.get_device(device_id)
        if not device:
            raise HTTPException(status_code=404, detail="Device not found")

        if updates.friendly_name:
            device_service.update_device_friendly_name(device_id, updates.friendly_name)
        if updates.device_type:
            device_service.update_device_type(device_id, updates.device_type)
        if updates.notes:
            device_service.set_device_notes(device_id, updates.notes)
        # 2026-03-11: Handle preferred_deco_node — "UNSET" means not provided
        if updates.preferred_deco_node != "UNSET":
            device_service.device_repo.update_device_metadata(
                device_id,
                preferred_deco_node=updates.preferred_deco_node
            )

        updated_device = device_service.get_device(device_id)
        return updated_device

    except Exception as e:
        logger.error(f"Failed to update device: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.delete("/api/devices/{device_id}")
def delete_device(device_id: str):
    """Permanently delete a device from the database"""
    if device_service is None:
        raise HTTPException(status_code=500, detail="Device service not initialized")

    device = device_service.get_device(device_id)
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")

    try:
        device_service.device_repo.delete(device_id)
        return {"success": True, "device_id": device_id}
    except Exception as e:
        logger.error(f"Failed to delete device {device_id}: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# Device Group endpoints
@app.post("/api/device-groups")
def create_device_group(group_data: DeviceGroupCreate):
    """Create a new device group"""
    if group_repo is None:
        raise HTTPException(status_code=500, detail="Group service not initialized")

    try:
        group_id = str(uuid.uuid4())
        group = group_repo.create_group(group_id, group_data.name, group_data.color)
        return group
    except Exception as e:
        logger.error(f"Failed to create group: {e}")
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/device-groups")
def list_device_groups():
    """List all device groups"""
    if group_repo is None:
        raise HTTPException(status_code=500, detail="Group service not initialized")

    try:
        groups = group_repo.list_all()
        return {
            "groups": groups,
            "total": len(groups)
        }
    except Exception as e:
        logger.error(f"Failed to list groups: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/device-groups/{group_id}")
def get_device_group(group_id: str):
    """Get group details with members"""
    if group_repo is None or member_repo is None:
        raise HTTPException(status_code=500, detail="Group service not initialized")

    try:
        group = group_repo.get_by_id(group_id)
        if not group:
            raise HTTPException(status_code=404, detail="Group not found")

        members = member_repo.get_group_members(group_id)
        return {
            **group,
            "members": members,
            "member_count": len(members)
        }
    except Exception as e:
        logger.error(f"Failed to get group: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.put("/api/device-groups/{group_id}")
def update_device_group(group_id: str, updates: DeviceGroupUpdate):
    """Update group metadata"""
    if group_repo is None:
        raise HTTPException(status_code=500, detail="Group service not initialized")

    try:
        group = group_repo.get_by_id(group_id)
        if not group:
            raise HTTPException(status_code=404, detail="Group not found")

        updated_group = group_repo.update_group(group_id, updates.name, updates.color)
        return updated_group
    except Exception as e:
        logger.error(f"Failed to update group: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.delete("/api/device-groups/{group_id}")
def delete_device_group(group_id: str):
    """Delete a device group"""
    if group_repo is None:
        raise HTTPException(status_code=500, detail="Group service not initialized")

    try:
        success = group_repo.delete_group(group_id)
        if not success:
            raise HTTPException(status_code=404, detail="Group not found")

        return {"success": True, "message": "Group deleted"}
    except Exception as e:
        logger.error(f"Failed to delete group: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/device-groups/{group_id}/members")
def add_device_to_group(group_id: str, member_data: DeviceGroupMemberAdd):
    """Add device to group"""
    if group_repo is None or member_repo is None:
        raise HTTPException(status_code=500, detail="Group service not initialized")

    try:
        group = group_repo.get_by_id(group_id)
        if not group:
            raise HTTPException(status_code=404, detail="Group not found")

        device = device_service.get_device(member_data.device_id)
        if not device:
            raise HTTPException(status_code=404, detail="Device not found")

        member_repo.add_member(group_id, member_data.device_id)
        return {"success": True, "message": "Device added to group"}
    except Exception as e:
        logger.error(f"Failed to add member: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.delete("/api/device-groups/{group_id}/members/{device_id}")
def remove_device_from_group(group_id: str, device_id: str):
    """Remove device from group"""
    if group_repo is None or member_repo is None:
        raise HTTPException(status_code=500, detail="Group service not initialized")

    try:
        success = member_repo.remove_member(group_id, device_id)
        if not success:
            raise HTTPException(status_code=404, detail="Membership not found")

        return {"success": True, "message": "Device removed from group"}
    except Exception as e:
        logger.error(f"Failed to remove member: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# Event and Alert Endpoints
# 2026-03-12: Added Query validation for limit/offset to prevent abuse
@app.get("/api/events")
def get_events(
    device_id: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    event_type: Optional[str] = None,
    limit: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
):
    """Get events with optional filtering"""
    if event_service is None:
        raise HTTPException(status_code=500, detail="Event service not initialized")

    try:
        events = event_service.get_events(
            device_id=device_id,
            start_date=start_date,
            end_date=end_date,
            event_type=event_type,
            limit=limit,
            offset=offset
        )
        count = event_service.get_event_count(
            device_id=device_id,
            start_date=start_date,
            end_date=end_date,
            event_type=event_type
        )
        return {
            "events": events,
            "total": count,
            "limit": limit,
            "offset": offset,
            "timestamp": datetime.now(timezone.utc).isoformat()
        }
    except Exception as e:
        logger.error(f"Failed to get events: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# 2026-03-12: Added Query validation for limit/offset
@app.get("/api/events/alerts")
def get_alerts(
    limit: int = Query(default=50, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
):
    """Get recent active (not dismissed) alerts"""
    if event_service is None:
        raise HTTPException(status_code=500, detail="Event service not initialized")

    try:
        alerts = event_service.get_alerts(dismissed=False, limit=limit, offset=offset)
        return {
            "alerts": alerts,
            "total": len(alerts),
            "timestamp": datetime.now(timezone.utc).isoformat()
        }
    except Exception as e:
        logger.error(f"Failed to get alerts: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/events/alerts/{alert_id}/dismiss")
def dismiss_alert(alert_id: str, body: AlertDismiss = None):
    """Dismiss an alert"""
    if event_service is None:
        raise HTTPException(status_code=500, detail="Event service not initialized")

    try:
        event_service.dismiss_alert(alert_id)
        return {
            "success": True,
            "alert_id": alert_id,
            "message": "Alert dismissed successfully"
        }
    except Exception as e:
        logger.error(f"Failed to dismiss alert: {e}")
        raise HTTPException(status_code=500, detail=str(e))



@app.get("/api/events/stats")
def get_event_stats():
    """Get event statistics"""
    if event_service is None:
        raise HTTPException(status_code=500, detail="Event service not initialized")

    try:
        stats = event_service.get_event_stats()
        return {
            "stats": stats,
            "timestamp": datetime.now(timezone.utc).isoformat()
        }
    except Exception as e:
        logger.error(f"Failed to get event stats: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# 2026-03-11: SPA catch-all — serve index.html for any non-API route
# This lets React Router handle client-side routing (e.g. /speed-insights)
@app.get("/{path:path}")
async def spa_catch_all(request: Request, path: str):
    """Catch-all: serve React index.html for non-API, non-static paths."""
    # Don't intercept API routes or static files
    if path.startswith("api/") or path.startswith("static/"):
        raise HTTPException(status_code=404, detail="Not found")
    # Try to serve the exact file (e.g. favicon.ico, manifest.json)
    # Only files inside the build folder: "..", absolute paths and symlinks that leave it get index.html instead.
    try:
        root = _FRONTEND_BUILD.resolve()
        exact = (root / path).resolve()
        inside = exact.is_relative_to(root) and exact.is_file()
    except (OSError, ValueError, RuntimeError):
        inside = False
    if inside:
        return FileResponse(str(exact))
    # Otherwise serve index.html for client-side routing
    if _FRONTEND_BUILD.is_dir():
        return FileResponse(str(_FRONTEND_BUILD / "index.html"))
    raise HTTPException(status_code=404, detail="Not found")


def run_server(cert_dir=None):
    """Resolve bind/TLS/auth policy and start uvicorn, or exit if the policy refuses."""
    from middleware import auth as auth_middleware
    from startup_policy import StartupPolicyError, describe_startup_config, resolve_startup_config

    # Judge auth by the key the middleware actually enforces, not a fresh env read,
    # so the policy can never report auth=on for an app that runs without it.
    env = dict(os.environ)
    env["HOMESENTINEL_API_KEY"] = auth_middleware.HOMESENTINEL_API_KEY
    if cert_dir:
        cert_file, key_file = os.path.join(cert_dir, "cert.pem"), os.path.join(cert_dir, "key.pem")
    else:
        cert_file, key_file = state_path("certs/cert.pem"), state_path("certs/key.pem")
    try:
        config = resolve_startup_config(env, cert_file, key_file)
    except StartupPolicyError as e:
        logger.error("Refusing to start: %s", e)
        raise SystemExit(1)

    logger.info(describe_startup_config(config))
    if not config.tls_enabled:
        logger.warning("SSL certificates not found, serving plain HTTP on %s", config.host)
    if config.insecure_override and not config.loopback:
        logger.warning(
            "HOMESENTINEL_ALLOW_INSECURE_BIND is set: non-loopback bind may lack API key auth or TLS"
        )
    # uvicorn >= 0.29 re-raises SIGTERM after its graceful shutdown. Exit 0 then: a stop
    # that was asked for is not a failure.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    options = dict(
        host=config.host,
        port=config.port,
        ssl_certfile=config.ssl_certfile,
        ssl_keyfile=config.ssl_keyfile,
        log_level="info",
        # /api/sse/events never ends by itself. Without a limit uvicorn waits forever on an
        # open dashboard and the shutdown hook never runs. 5 seconds stays below launchd's
        # exit timeout.
        timeout_graceful_shutdown=5,
    )
    # A local install also serves the dashboard over plain HTTP on loopback.
    ui_port = env.get("HOMESENTINEL_UI_PORT")
    sock = bind_ui_socket(int(ui_port)) if ui_port else None
    if sock is not None:
        serve_with_ui_port(app, options, sock)
    else:
        uvicorn.run(app, **options)


if __name__ == "__main__":
    run_server()
