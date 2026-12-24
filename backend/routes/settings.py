"""
Settings API Routes
Endpoints for managing Deco/Chester/HiBoost credentials
"""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from typing import Optional, Dict, Any
import ipaddress
import logging
import os
import socket
from urllib.parse import urlsplit

import requests
from routes.hiboost import require_hiboost_enabled

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/settings", tags=["settings"])

# Global references (injected from main.py)
db = None
deco_client = None
chester_client = None
hiboost_client = None


class DecoCredentials(BaseModel):
    username: str
    password: str
    mode: str = "cloud"  # "cloud" or "local"
    local_endpoint: Optional[str] = None


class ChesterCredentials(BaseModel):
    host: str = "192.168.12.1"
    port: int = 80
    username: str = "admin"
    password: str
    use_https: bool = False
    verify_ssl: bool = False


class HiBoostCredentials(BaseModel):
    account: str
    password: str


def set_db(database):
    global db
    db = database


def set_deco_client(client):
    global deco_client
    deco_client = client


def set_chester_client(client):
    global chester_client
    chester_client = client


def set_hiboost_client(client):
    global hiboost_client
    hiboost_client = client


# 2026-03-12: Extracted _get_setting/_set_setting to utils.py for reuse
from services import availability
from utils import get_setting as _get_setting_impl, set_setting as _set_setting_impl

# 2026-03-12: Encrypted credential storage
from utils import store_encrypted_setting, load_encrypted_setting


def _get_setting(key: str) -> Optional[str]:
    """Get a setting value from the database (delegates to shared utils)."""
    if db is None:
        return None
    try:
        with db.get_connection() as conn:
            return _get_setting_impl(conn, key)
    except Exception as e:
        logger.error(f"Failed to get setting {key}: {e}")
        return None


def _set_setting(key: str, value: str):
    """Set a setting value in the database (delegates to shared utils)."""
    if db is None:
        raise HTTPException(status_code=500, detail="Database not initialized")
    try:
        with db.get_connection() as conn:
            _set_setting_impl(conn, key, value)
    except Exception as e:
        logger.error(f"Failed to set setting {key}: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to save setting: {e}")


def _local_address(endpoint: Optional[str]) -> str:
    """The saved address of the main Deco, else DECO_LOCAL_ENDPOINT, else none.

    Never a guess: a local login sends the password to whatever answers there.
    """
    return endpoint or os.getenv("DECO_LOCAL_ENDPOINT", "")


def _use_cloud(local_endpoint: Optional[str]) -> None:
    deco_client.use_cloud = True
    deco_client.active_endpoint = deco_client.cloud_endpoint
    deco_client.verify_ssl = True
    # Node, rename and mesh calls go to the router itself in cloud mode too.
    deco_client.local_endpoint = _local_address(local_endpoint)


def _check_local_endpoint(endpoint: Optional[str]) -> None:
    """Refuse an address that is not a plain http(s) address of a device on the LAN."""
    if not endpoint:
        return
    problem = HTTPException(
        status_code=400,
        detail="The local endpoint must be the http or https address of a device on "
        "your network, such as http://192.168.1.1",
    )
    try:
        url = urlsplit(endpoint)
        host, port = url.hostname, url.port
        plain = url.path in ("", "/") and "@" not in url.netloc
        if url.scheme not in ("http", "https") or not host or not plain:
            raise problem
        if "?" in endpoint or "#" in endpoint:
            raise problem
        found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        addresses = [ipaddress.ip_address(entry[4][0]) for entry in found]
    except (OSError, ValueError):
        raise problem from None
    for address in addresses:
        # Not every Python version sees ::ffff:127.0.0.1 as loopback.
        address = getattr(address, "ipv4_mapped", None) or address
        if (
            not address.is_private
            or address.is_loopback
            or address.is_link_local
            or address.is_unspecified
            or address.is_multicast
        ):
            raise problem


def _saved_deco_credentials() -> Dict[str, Any]:
    if db is None:
        return {}
    try:
        with db.get_connection() as conn:
            return load_encrypted_setting(conn, "deco_credentials") or {}
    except Exception as e:
        logger.warning(f"Failed to load Deco credentials: {e}")
        return {}


def load_deco_credentials_on_startup():
    """Load Deco credentials — env vars take priority over DB.

    # 2026-03-10: Prefer env vars (DECO_USERNAME, DECO_PASSWORD, DECO_MODE,
    # DECO_LOCAL_ENDPOINT) so secrets don't need to live in the database.
    """
    if deco_client is None:
        return

    # Check env vars first
    env_user = os.getenv("DECO_USERNAME", "")
    env_pass = os.getenv("DECO_PASSWORD", "")
    env_mode = os.getenv("DECO_MODE", "")
    env_endpoint = os.getenv("DECO_LOCAL_ENDPOINT", "")
    creds = _saved_deco_credentials()

    if env_user and env_pass:
        deco_client.username = env_user
        deco_client.password = env_pass
        mode = env_mode or "cloud"
        # The address can be saved in Settings while the login is in the environment.
        env_endpoint = env_endpoint or creds.get("local_endpoint")
        if mode == "local":
            local_ep = _local_address(env_endpoint)
            deco_client.use_cloud = False
            deco_client.active_endpoint = local_ep
            deco_client.local_endpoint = local_ep
            deco_client.verify_ssl = False
            deco_client.username = "admin"
        else:
            _use_cloud(env_endpoint)
        logger.info(f"Loaded Deco credentials from environment (mode: {mode})")
        return

    # Fall back to DB (2026-03-12: now using encrypted storage with plaintext fallback)
    if not creds:
        return

    try:
        deco_client.username = creds.get("username", "")
        deco_client.password = creds.get("password", "")

        mode = creds.get("mode", "cloud")
        if mode == "local":
            # Older versions saved null here when the field was left empty.
            local_ep = _local_address(creds.get("local_endpoint"))
            deco_client.use_cloud = False
            deco_client.active_endpoint = local_ep
            deco_client.local_endpoint = local_ep
            deco_client.verify_ssl = False
            # Local Deco API always uses "admin" as the username, not the cloud email
            deco_client.username = "admin"
        else:
            _use_cloud(creds.get("local_endpoint"))

        logger.info(f"Loaded Deco credentials from database (mode: {mode}, encrypted)")
    except Exception as e:
        logger.warning(f"Failed to load Deco credentials: {e}")


def load_chester_credentials_on_startup():
    """Load Chester credentials — env vars take priority over DB.

    # 2026-03-10: Prefer env vars (CHESTER_HOST, CHESTER_PASSWORD, etc.)
    """
    if chester_client is None:
        return

    # Check env vars first
    env_pass = os.getenv("CHESTER_PASSWORD", "")
    if env_pass:
        chester_client.set_credentials(
            host=os.getenv("CHESTER_HOST", "192.168.12.1"),
            username=os.getenv("CHESTER_USERNAME", "admin"),
            password=env_pass,
            port=int(os.getenv("CHESTER_PORT", "80")),
            use_https=os.getenv("CHESTER_USE_HTTPS", "false").lower() == "true",
            verify_ssl=os.getenv("CHESTER_VERIFY_SSL", "false").lower() == "true",
        )
        logger.info("Loaded Chester credentials from environment")
        return

    # Fall back to DB (2026-03-12: now using encrypted storage with plaintext fallback)
    if db is None:
        return
    try:
        with db.get_connection() as conn:
            creds = load_encrypted_setting(conn, "chester_credentials")
    except Exception as e:
        logger.warning(f"Failed to load Chester credentials: {e}")
        return
    if not creds:
        return

    try:
        chester_client.set_credentials(
            host=creds.get("host", "192.168.12.1"),
            username=creds.get("username", "admin"),
            password=creds.get("password", ""),
            port=int(creds.get("port", 80)),
            use_https=bool(creds.get("use_https", False)),
            verify_ssl=bool(creds.get("verify_ssl", False)),
        )
        logger.info("Loaded Chester credentials from database (encrypted)")
    except Exception as e:
        logger.warning(f"Failed to load Chester credentials: {e}")


@router.post("/deco/credentials")
def save_deco_credentials(creds: DecoCredentials) -> Dict[str, Any]:
    """Save Deco credentials and update the client"""
    availability.reset()
    if deco_client is None:
        raise HTTPException(status_code=500, detail="Deco client not initialized")
    _check_local_endpoint(creds.local_endpoint)

    # 2026-03-12: Save to database with encryption
    creds_data = {
        "username": creds.username,
        "password": creds.password,
        "mode": creds.mode,
        "local_endpoint": creds.local_endpoint,
    }
    with db.get_connection() as conn:
        store_encrypted_setting(conn, "deco_credentials", creds_data)

    # Update the client
    deco_client.username = creds.username
    deco_client.password = creds.password

    if creds.mode == "local":
        local_ep = _local_address(creds.local_endpoint)
        deco_client.use_cloud = False
        deco_client.active_endpoint = local_ep
        deco_client.local_endpoint = local_ep
        deco_client.verify_ssl = False
        deco_client.username = "admin"
    else:
        _use_cloud(creds.local_endpoint)

    # Clear any existing session, cloud and local. The local one belongs to the old address.
    deco_client._session_token = None
    deco_client._token_expiry = None
    deco_client._stok = ""
    deco_client._sysauth = ""
    deco_client._local_logged = False

    return {
        "success": True,
        "message": "Deco credentials saved",
        "mode": creds.mode,
        "endpoint": deco_client.active_endpoint,
    }


@router.get("/deco/status")
def get_deco_status() -> Dict[str, Any]:
    """Get Deco connection status (without exposing credentials)"""
    if deco_client is None:
        return {
            "configured": False,
            "authenticated": False,
            "mode": None,
            "endpoint": None,
        }

    has_credentials = bool(deco_client.username and deco_client.password)
    # Only an address somebody chose, so that saving the form does not store a default.
    local = deco_client.local_endpoint
    if local == deco_client.DEFAULT_LOCAL_ENDPOINT:
        local = None
    return {
        **availability.status(deco_client.active_endpoint, deco_client.local_endpoint),
        "configured": has_credentials,
        "authenticated": deco_client.is_authenticated(),
        "mode": "cloud" if deco_client.use_cloud else "local",
        "endpoint": deco_client.active_endpoint,
        "local_endpoint": local or None,
        "username": deco_client.username if has_credentials else None,
    }


def _local_failure_reason(error: Optional[BaseException]) -> str:
    """A fixed hint for a failed local login.

    The error itself can quote what the address answered, and the caller chose the
    address, so it is not returned. That way this cannot be used to read other services.
    """
    from services.deco_client import HAS_CRYPTO, InvalidCredentialsError

    if not HAS_CRYPTO:
        return "the server lacks the pycryptodome package"
    while error is not None:
        if isinstance(error, InvalidCredentialsError):
            return "the Deco refused the login"
        if isinstance(error, requests.exceptions.TooManyRedirects):
            return "the address redirects to another one"
        if isinstance(error, requests.exceptions.Timeout):
            return "the address did not answer in time"
        if isinstance(error, requests.exceptions.ConnectionError):
            return "the address could not be reached"
        error = error.__cause__ or error.__context__
    return "the address did not answer like a Deco"


@router.post("/deco/test")
def test_deco_connection(creds: DecoCredentials) -> Dict[str, Any]:
    """Test Deco connection with provided credentials"""
    availability.reset()
    from services.deco_client import (
        DecoClient,
        InvalidCredentialsError,
        APIConnectionError,
    )

    def failure(kind: str, error: Exception) -> Dict[str, Any]:
        if creds.mode == "cloud":
            message = f"{kind}: {error}"
        else:
            reason = _local_failure_reason(error)
            logger.warning(f"Local Deco test failed: {reason} ({type(error).__name__})")
            message = f"{kind}: {reason}."
        return {"success": False, "message": message, "mode": creds.mode}

    _check_local_endpoint(creds.local_endpoint)
    address = _local_address(creds.local_endpoint)
    if creds.mode == "local" and not address:
        return {
            "success": False,
            "message": "Enter the address of the main Deco, or set DECO_LOCAL_ENDPOINT.",
            "mode": creds.mode,
        }
    try:
        test_client = DecoClient(
            use_cloud=(creds.mode == "cloud"),
            local_endpoint=address,
            verify_ssl=(creds.mode == "cloud"),
        )
        test_client._http_session.max_redirects = 0
        test_client.authenticate(creds.username, creds.password)
        test_client.close()

        return {
            "success": True,
            "message": "Connection successful",
            "mode": creds.mode,
        }
    except InvalidCredentialsError as e:
        return failure("Authentication failed", e)
    except APIConnectionError as e:
        return failure("Connection failed", e)
    except Exception as e:
        return failure("Error", e)


@router.post("/chester/credentials")
def save_chester_credentials(creds: ChesterCredentials) -> Dict[str, Any]:
    """Save Chester router credentials and update client config"""
    availability.reset()
    if chester_client is None:
        raise HTTPException(status_code=500, detail="Chester client not initialized")

    # 2026-03-12: Save to database with encryption
    creds_data = {
        "host": creds.host,
        "port": creds.port,
        "username": creds.username,
        "password": creds.password,
        "use_https": creds.use_https,
        "verify_ssl": creds.verify_ssl,
    }
    with db.get_connection() as conn:
        store_encrypted_setting(conn, "chester_credentials", creds_data)

    chester_client.set_credentials(
        host=creds.host,
        username=creds.username,
        password=creds.password,
        port=creds.port,
        use_https=creds.use_https,
        verify_ssl=creds.verify_ssl,
    )

    return {
        "success": True,
        "message": "Chester credentials saved",
        "endpoint": chester_client.base_url,
    }


@router.get("/chester/status")
def get_chester_status() -> Dict[str, Any]:
    """Get Chester connection status (without exposing password)"""
    if chester_client is None:
        return {
            "configured": False,
            "authenticated": False,
            "host": None,
            "endpoint": None,
        }

    has_credentials = bool(chester_client.username and chester_client.password)
    return {
        **availability.status(chester_client.base_url),
        "configured": has_credentials,
        "authenticated": not chester_client._needs_login()
        if has_credentials
        else False,
        "host": chester_client.host,
        "endpoint": chester_client.base_url,
        "username": chester_client.username if has_credentials else None,
        "use_https": chester_client.use_https,
    }


@router.post("/chester/test")
def test_chester_connection(creds: ChesterCredentials) -> Dict[str, Any]:
    """Test Chester/OpenWrt connection with provided credentials"""
    availability.reset()
    from services.chester_client import ChesterClient

    test_client = ChesterClient(
        host=creds.host,
        username=creds.username,
        password=creds.password,
        port=creds.port,
        use_https=creds.use_https,
        verify_ssl=creds.verify_ssl,
    )
    try:
        result = test_client.test_connection()
        board = result.get("board", {})
        return {
            "success": True,
            "message": "Connection successful",
            "board_model": board.get("model"),
            "board_release": board.get("release"),
            "endpoint": test_client.base_url,
        }
    except Exception as e:
        return {
            "success": False,
            "message": f"Connection failed: {e}",
            "endpoint": test_client.base_url,
        }
    finally:
        test_client.close()


# ── HiBoost Settings ─────────────────────────────────────────────────────────


def load_hiboost_credentials_on_startup():
    """Load HiBoost credentials — env vars take priority over DB."""
    if hiboost_client is None:
        return

    env_account = os.getenv("HIBOOST_ACCOUNT", "")
    env_password = os.getenv("HIBOOST_PASSWORD", "")

    if env_account and env_password:
        hiboost_client.set_credentials(account=env_account, password=env_password)
        logger.info("Loaded HiBoost credentials from environment")
        return

    if db is None:
        return
    try:
        with db.get_connection() as conn:
            creds = load_encrypted_setting(conn, "hiboost_credentials")
    except Exception as e:
        logger.warning(f"Failed to load HiBoost credentials: {e}")
        return
    if not creds:
        return

    try:
        hiboost_client.set_credentials(
            account=creds.get("account", ""),
            password=creds.get("password", ""),
        )
        logger.info("Loaded HiBoost credentials from database (encrypted)")
    except Exception as e:
        logger.warning(f"Failed to load HiBoost credentials: {e}")


@router.post("/hiboost/credentials", dependencies=[Depends(require_hiboost_enabled)])
def save_hiboost_credentials(creds: HiBoostCredentials) -> Dict[str, Any]:
    """Save HiBoost Signal Supervisor credentials."""
    availability.reset()
    if hiboost_client is None:
        raise HTTPException(status_code=500, detail="HiBoost client not initialized")

    creds_data = {"account": creds.account, "password": creds.password}
    with db.get_connection() as conn:
        store_encrypted_setting(conn, "hiboost_credentials", creds_data)

    hiboost_client.set_credentials(account=creds.account, password=creds.password)

    return {"success": True, "message": "HiBoost credentials saved"}


@router.get("/hiboost/status", dependencies=[Depends(require_hiboost_enabled)])
def get_hiboost_settings_status() -> Dict[str, Any]:
    """Get HiBoost connection status (without exposing password)."""
    if hiboost_client is None:
        return {"configured": False, "authenticated": False, "account": None}

    has_credentials = bool(hiboost_client.account and hiboost_client.password)
    return {
        **availability.status(hiboost_client.api_url),
        "configured": has_credentials,
        "authenticated": not hiboost_client._needs_login()
        if has_credentials
        else False,
        "account": hiboost_client.account if has_credentials else None,
    }


@router.post("/hiboost/test", dependencies=[Depends(require_hiboost_enabled)])
def test_hiboost_connection(creds: HiBoostCredentials) -> Dict[str, Any]:
    """Test HiBoost Signal Supervisor connection with provided credentials."""
    availability.reset()
    from services.hiboost_client import HiBoostClient

    test_client = HiBoostClient(account=creds.account, password=creds.password)
    try:
        result = test_client.test_connection()
        return {
            "success": True,
            "message": "Connection successful",
            "device_count": result.get("device_count", 0),
            "online": result.get("online", 0),
        }
    except Exception as e:
        return {"success": False, "message": f"Connection failed: {e}"}
    finally:
        test_client.close()
