"""
Deco Service for HomeSentinel
Manages Deco node data retrieval, enrichment, and caching
"""

import threading
import logging
import base64
from typing import List, Dict, Any, Optional
from datetime import datetime
from services.deco_client import (
    WIFI_HOST_BAND_LABELS,
    APIConnectionError,
    DecoClient,
    InvalidCredentialsError,
)
from services.synchronized import synchronized

logger = logging.getLogger(__name__)


WIFI_UPDATE_UNSUPPORTED_MESSAGE = (
    "WiFi changes need the local Deco API (DECO_MODE=local); change them in the Deco app"
)
BAND_STEERING_UNSUPPORTED_MESSAGE = "Changing band steering isn't supported"


class WiFiConfigValidationError(ValueError):
    """Raised for a WiFi change request that is rejected before contacting the router."""


class WiFiUpdateNotSupportedError(NotImplementedError):
    """Raised when a WiFi change is requested but the Deco client can't write it (cloud mode)."""


class DecoService:
    """
    Service for managing Deco node data with caching and enrichment
    """

    # Cache TTL in seconds (60 seconds)
    CACHE_TTL = 60

    def __init__(self, deco_client: Optional[DecoClient] = None):
        """
        Initialize Deco service

        Args:
            deco_client: DecoClient instance (creates new one if not provided)
        """
        self.deco_client = deco_client or DecoClient()
        self._lock = threading.RLock()
        self._device_repo = None  # 2026-03-10: Set via set_device_repo() to sync node status to network_devices
        self._nodes_cache: Optional[List[Dict[str, Any]]] = None
        self._cache_timestamp: Optional[datetime] = None
        self._wifi_config_cache: Optional[Dict[str, Any]] = None
        self._wifi_config_timestamp: Optional[datetime] = None
        self._qos_cache: Optional[Dict[str, Any]] = None
        self._qos_timestamp: Optional[datetime] = None

    def set_device_repo(self, device_repo):
        """Inject device repo so we can sync Deco node status to network_devices table."""
        self._device_repo = device_repo

    def _sync_online_nodes_to_devices(self, enriched_nodes):
        """2026-03-10: Mark Deco node MACs as online in network_devices when confirmed online."""
        if not self._device_repo:
            return
        try:
            # Build MAC→device_id lookup from DB (one query)
            all_devices = self._device_repo.list_all()
            mac_to_device = {d["mac_address"].lower(): d for d in all_devices if d.get("mac_address")}

            for node in enriched_nodes:
                if node["status"] != "online":
                    continue
                raw = node.get("raw_data", {})
                # 2026-03-14: cloud API uses "deviceMac" (no separators), local API uses "mac" (dashes)
                raw_mac = (raw.get("deviceMac") or raw.get("mac") or "").strip()
                if not raw_mac:
                    continue
                # Normalize both formats to lowercase colon-separated
                raw_mac_clean = raw_mac.replace("-", "").replace(":", "")
                if len(raw_mac_clean) != 12:
                    continue
                normalized = ":".join(raw_mac_clean[i:i+2] for i in range(0, 12, 2)).lower()
                device = mac_to_device.get(normalized)
                if device and device.get("status") != "online":
                    self._device_repo.mark_online(device["device_id"])
                    logger.info(f"Synced Deco node {node['node_name']} ({normalized}) to online in network_devices")
        except Exception as e:
            logger.debug(f"Failed to sync Deco node statuses: {e}")

    @synchronized("_lock")
    def get_nodes_with_details(self) -> List[Dict[str, Any]]:
        """
        Get list of Deco nodes with enriched details

        Returns:
            List of node information dictionaries with enriched details:
            - node_id: Unique node identifier
            - node_name: Human-readable node name
            - firmware_version: Current firmware version
            - uptime_seconds: Node uptime in seconds
            - connected_clients: Number of connected clients on this node
            - signal_strength: Signal strength indicator (0-100%)
            - model: Node model name
            - status: Node operational status
            - last_updated: Timestamp of last data update

        Raises:
            InvalidCredentialsError: If not authenticated with Deco API
            APIConnectionError: If API request fails
        """
        # Check if cache is still valid
        if self._is_cache_valid():
            logger.debug("Returning cached node list")
            # 2026-03-10: Still sync on cached returns in case device_repo wasn't ready on first call
            self._sync_online_nodes_to_devices(self._nodes_cache)
            return self._nodes_cache

        try:
            # 2026-03-14: Use get_topology_local() exclusively — it uses _local_api_lock
            # and a fresh temp client, avoiding session races with the persistent deco_client.
            # get_node_list() / get_client_list() called directly on the persistent client
            # bypassed the lock and caused "Empty data field" session conflicts.
            logger.info("Fetching fresh node list from Deco API (via topology local)")
            topology = self.deco_client.get_topology_local()
            raw_nodes = topology.get("nodes", [])
            node_clients_map = topology.get("node_clients", {})

            # Aggregate all clients across nodes into a flat list for compatibility
            local_clients = []
            for clients in node_clients_map.values():
                local_clients.extend(clients)

            # Build clients_by_node index from the per-node topology data
            clients_by_node = {}
            for node in raw_nodes:
                node_mac = node.get("mac", "")
                if node_mac in node_clients_map:
                    clients_by_node[node_mac] = [self._extract_client_details(c) for c in node_clients_map[node_mac]]

            # Build set of node MACs that have clients connected (from topology local data)
            nodes_with_clients = set()
            for node_mac, clients in node_clients_map.items():
                online_clients = [c for c in clients if c.get("online", True)]
                if online_clients:
                    # node_mac from topology is in AA-BB-CC-DD-EE-FF format
                    nodes_with_clients.add(node_mac.upper().replace("-", ":"))

            # Enrich nodes with additional data
            enriched_nodes = []
            for node in raw_nodes:
                enriched_node = self._enrich_node_data(node, clients_by_node)
                enriched_nodes.append(enriched_node)

            # Mark nodes online if they have clients (local API is authoritative)
            for node in enriched_nodes:
                if node["status"] == "offline":
                    node_mac = (node.get("raw_data", {}).get("deviceMac", "")
                                or node.get("raw_data", {}).get("mac", "")).upper().replace("-", ":")
                    if node_mac in nodes_with_clients:
                        node["status"] = "online"
                        logger.info(f"Node {node['node_name']} marked online (has clients via topology)")

            # If local API returned clients but all satellites offline, mark all online.
            # Rationale: a mesh with many clients can't have only 1 node working.
            offline_satellites = [n for n in enriched_nodes if n["status"] == "offline"]
            if local_clients and len(local_clients) > 10 and len(offline_satellites) == len(enriched_nodes) - 1:
                for node in offline_satellites:
                    node["status"] = "online"
                logger.info(f"Marked {len(offline_satellites)} satellite nodes online (mesh has {len(local_clients)} clients)")

            # 2026-03-10: Sync online Deco nodes to network_devices table
            self._sync_online_nodes_to_devices(enriched_nodes)

            # Update cache
            self._nodes_cache = enriched_nodes
            self._cache_timestamp = datetime.now()

            logger.info(f"Retrieved and cached {len(enriched_nodes)} nodes")
            return enriched_nodes

        except InvalidCredentialsError as e:
            logger.error(f"Authentication failed: {e}")
            raise
        except APIConnectionError as e:
            logger.error(f"API connection error: {e}")
            raise

    def get_node_by_id(self, node_id: str) -> Optional[Dict[str, Any]]:
        """
        Get detailed information for a specific node

        Args:
            node_id: Unique node identifier

        Returns:
            Node information dictionary or None if not found

        Raises:
            InvalidCredentialsError: If not authenticated with Deco API
            APIConnectionError: If API request fails
        """
        nodes = self.get_nodes_with_details()
        for node in nodes:
            if node.get("node_id") == node_id:
                return node
        return None

    def _is_cache_valid(self) -> bool:
        """
        Check if current cache is still valid

        Returns:
            True if cache exists and is within TTL, False otherwise
        """
        if not self._nodes_cache or not self._cache_timestamp:
            return False

        age = (datetime.now() - self._cache_timestamp).total_seconds()
        is_valid = age < self.CACHE_TTL

        if is_valid:
            logger.debug(f"Cache is valid ({age:.1f}s old, TTL: {self.CACHE_TTL}s)")
        else:
            logger.debug(f"Cache expired ({age:.1f}s old, TTL: {self.CACHE_TTL}s)")

        return is_valid

    def _normalize_node_status(self, raw_status: Any, raw_node: Dict[str, Any], connected_clients: int) -> str:
        """Normalize status variants to online/offline with sensible fallbacks."""
        # TP-Link cloud API returns status as int: 1=online, 0=offline
        if isinstance(raw_status, int):
            return "online" if raw_status >= 1 else "offline"

        status_text = str(raw_status or "").strip().lower()
        if status_text in {"online", "connected", "active", "up", "1", "true"}:
            return "online"
        if status_text in {"offline", "disconnected", "inactive", "down", "0", "false"}:
            return "offline"

        # Boolean hints from raw payload
        for key in ("online", "isOnline", "is_online", "connected", "isConnected", "active"):
            if key in raw_node and isinstance(raw_node.get(key), bool):
                return "online" if raw_node.get(key) else "offline"

        # If we can see clients attached, the node is online.
        if connected_clients > 0:
            return "online"

        # Default to online for unknown status to avoid false offline alarms.
        return "online"

    def _decode_node_alias(self, alias_value: Any) -> Optional[str]:
        """Decode TP-Link alias values that may be base64-encoded."""
        if not alias_value:
            return None
        alias_text = str(alias_value).strip()
        if not alias_text:
            return None
        # Already plain text
        if any(ch in alias_text for ch in (" ", "-", "_")) and "=" not in alias_text:
            return alias_text
        try:
            decoded = base64.b64decode(alias_text, validate=True).decode("utf-8", errors="ignore").strip()
            if decoded:
                return decoded
        except Exception:
            return alias_text
        return alias_text

    def _decode_nickname(self, nickname: Any) -> Any:
        """Decode a base64 local-API nickname, keeping the original if it isn't valid base64/UTF-8."""
        if not nickname:
            return nickname
        try:
            return base64.b64decode(str(nickname), validate=True).decode("utf-8")
        except Exception:
            return nickname

    def _extract_client_details(self, raw_client: Dict[str, Any]) -> Dict[str, Any]:
        """Normalize a raw Deco client object for UI consumption."""
        return {
            "name": (
                raw_client.get("clientName")
                or raw_client.get("client_name")
                or raw_client.get("name")
                or raw_client.get("nickname")
                or "Unknown"
            ),
            "mac_address": raw_client.get("macAddress") or raw_client.get("mac_address") or "",
            "ip_address": raw_client.get("ipAddress") or raw_client.get("ip_address") or raw_client.get("ip") or "",
            "connection_type": raw_client.get("connectionType") or raw_client.get("connection_type") or "",
            "signal_rssi": raw_client.get("rssi") or raw_client.get("signalRSSI") or raw_client.get("signal_rssi"),
            "raw_data": raw_client,
        }

    def _build_node_client_index(
        self, raw_nodes: List[Dict[str, Any]], raw_clients: List[Dict[str, Any]]
    ) -> Dict[str, List[Dict[str, Any]]]:
        """
        Build node_id -> clients mapping from noisy Deco payloads.
        Supports mapping by node ID and node MAC address.
        """
        node_index: Dict[str, List[Dict[str, Any]]] = {}
        node_aliases: Dict[str, str] = {}

        for raw_node in raw_nodes:
            node_id = str(
                raw_node.get("nodeID")
                or raw_node.get("node_id")
                or raw_node.get("deviceId")
                or raw_node.get("device_id")
                or raw_node.get("id")
                or raw_node.get("macAddress")
                or raw_node.get("mac_address")
                or "unknown"
            )
            node_index[node_id] = []

            for alias in (
                raw_node.get("nodeID"),
                raw_node.get("node_id"),
                raw_node.get("deviceId"),
                raw_node.get("device_id"),
                raw_node.get("id"),
                raw_node.get("macAddress"),
                raw_node.get("mac_address"),
            ):
                if alias:
                    node_aliases[str(alias).lower()] = node_id

        for raw_client in raw_clients:
            candidate_keys = [
                raw_client.get("nodeID"),
                raw_client.get("node_id"),
                raw_client.get("nodeId"),
                raw_client.get("connectedTo"),
                raw_client.get("connected_to"),
                raw_client.get("parentDeviceId"),
                raw_client.get("parent_device_id"),
                raw_client.get("apMac"),
                raw_client.get("ap_mac"),
            ]

            resolved_node_id = None
            for key in candidate_keys:
                if key is None:
                    continue
                key_text = str(key).strip()
                if not key_text:
                    continue
                key_lower = key_text.lower()
                if key_text in node_index:
                    resolved_node_id = key_text
                    break
                if key_lower in node_aliases:
                    resolved_node_id = node_aliases[key_lower]
                    break

            if not resolved_node_id and len(node_index) == 1:
                # Single-node fallback when client payload doesn't include node mapping
                resolved_node_id = next(iter(node_index.keys()))

            if resolved_node_id:
                node_index.setdefault(resolved_node_id, []).append(self._extract_client_details(raw_client))

        return node_index

    def _enrich_node_data(
        self, raw_node: Dict[str, Any], clients_by_node: Optional[Dict[str, List[Dict[str, Any]]]] = None
    ) -> Dict[str, Any]:
        """
        Enrich raw node data with formatted and calculated fields

        Args:
            raw_node: Raw node data from Deco API

        Returns:
            Enriched node data dictionary
        """
        # Extract base node information. Local LuCI device_list nodes carry both
        # `mac` and `device_id`; node_clients is keyed by mac, so mac wins.
        node_id = (
            raw_node.get("mac")
            or raw_node.get("nodeID")
            or raw_node.get("node_id")
            or raw_node.get("deviceId")
            or raw_node.get("device_id")
            or raw_node.get("id")
            or raw_node.get("macAddress")
            or raw_node.get("mac_address")
            or "unknown"
        )
        node_name = (
            raw_node.get("nodeName")
            or raw_node.get("node_name")
            or raw_node.get("name")
            or self._decode_nickname(raw_node.get("nickname"))
            or self._decode_node_alias(raw_node.get("alias"))
            or f"Node {node_id}"
        )

        # Extract firmware version
        firmware = (
            raw_node.get("fwVersion")
            or raw_node.get("fwVer")
            or raw_node.get("firmware_version")
            or raw_node.get("firmwareVersion")
            or raw_node.get("swVersion")
            or raw_node.get("sw_version")
            or raw_node.get("software_ver")
            or "unknown"
        )

        # Extract uptime (may be in seconds or milliseconds)
        uptime_raw = raw_node.get("uptime")
        if uptime_raw is None:
            uptime_raw = raw_node.get("uptimeSeconds")
        if uptime_raw is None:
            uptime_raw = raw_node.get("uptime_seconds")
        if uptime_raw is None:
            uptime_raw = raw_node.get("upTime")
        if uptime_raw is None:
            uptime_raw = raw_node.get("up_time")
        if uptime_raw is None:
            uptime_raw = 0
        # If uptime is in milliseconds (> 100 years in seconds), convert to seconds
        if uptime_raw > 3153600000:  # ~100 years in seconds
            uptime_seconds = int(uptime_raw / 1000)
        else:
            uptime_seconds = int(uptime_raw)

        # Extract connected clients
        node_clients: List[Dict[str, Any]] = []
        if clients_by_node:
            node_clients = clients_by_node.get(str(node_id), [])
        connected_clients_raw = (
            raw_node.get("connectedClients")
            or raw_node.get("connected_clients")
            or raw_node.get("clientNum")
            or raw_node.get("client_num")
            or raw_node.get("connectedClientNum")
        )
        try:
            connected_clients = (
                int(connected_clients_raw) if connected_clients_raw is not None else len(node_clients)
            )
        except (TypeError, ValueError):
            connected_clients = len(node_clients)

        # Calculate signal strength (0-100%)
        # Deco API may provide signal as RSSI (negative dBm) or as a percentage
        signal_rssi = (
            raw_node.get("signalRSSI")
            or raw_node.get("signal_rssi")
            or raw_node.get("rssi")
            or raw_node.get("signal")
            or raw_node.get("signalStrength")
            or raw_node.get("signal_strength")
        )
        signal_strength = self._calculate_signal_strength(signal_rssi)

        # Extract model information
        model = (
            raw_node.get("modelName")
            or raw_node.get("model_name")
            or raw_node.get("model")
            or raw_node.get("deviceModel")
            or raw_node.get("device_model")
            or raw_node.get("deviceName")
            or raw_node.get("productModel")
            or raw_node.get("product_model")
            or raw_node.get("hwType")
            or "unknown"
        )

        # Extract status — use 'is not None' to avoid skipping falsy 0
        raw_status = raw_node.get("status")
        if raw_status is None:
            raw_status = raw_node.get("nodeStatus")
        if raw_status is None:
            raw_status = raw_node.get("node_status")
        status = self._normalize_node_status(raw_status, raw_node, connected_clients)

        # Create enriched node object
        enriched_node = {
            "node_id": str(node_id),
            "node_name": str(node_name),
            "firmware_version": str(firmware),
            "uptime_seconds": uptime_seconds,
            "connected_clients": int(connected_clients),
            "signal_strength": int(signal_strength),
            "model": str(model),
            "status": str(status),
            "clients": node_clients,
            "last_updated": datetime.now().isoformat(),
            "raw_data": raw_node,  # Include raw data for debugging
        }

        return enriched_node

    def _calculate_signal_strength(self, signal_value: Any) -> int:
        """
        Calculate signal strength percentage from RSSI or raw value

        Args:
            signal_value: Signal value (RSSI in dBm or percentage)

        Returns:
            Signal strength as percentage (0-100)
        """
        try:
            if signal_value in (None, "", "unknown"):
                return 0

            signal_int = int(signal_value)

            # If value is negative (RSSI in dBm), convert to percentage
            if signal_int < 0:
                # RSSI conversion: -100dBm = 0%, -30dBm = 100%
                # Formula: percentage = 2 * (signal + 100)
                percentage = max(0, min(100, 2 * (signal_int + 100)))
                return percentage
            # If value is already a percentage (0-100), use as-is
            elif signal_int <= 100:
                return signal_int
            # If value is in unexpected range, normalize to 0-100
            else:
                # Assume 0-255 scale, convert to percentage
                return max(0, min(100, int((signal_int / 255) * 100)))

        except (ValueError, TypeError):
            logger.warning(f"Could not parse signal value: {signal_value}")
            return 0

    @synchronized("_lock")
    def clear_cache(self) -> None:
        """Clear the node cache"""
        self._nodes_cache = None
        self._cache_timestamp = None
        self._wifi_config_cache = None
        self._wifi_config_timestamp = None
        self._qos_cache = None
        self._qos_timestamp = None
        logger.info("All caches cleared")

    @synchronized("_lock")
    def get_wifi_config(self) -> Dict[str, Any]:
        """
        Get WiFi configuration from Deco API

        Returns:
            WiFi configuration dictionary containing:
            - ssid: Network name(s)
            - bands: Supported bands (2.4 GHz, 5 GHz, 6 GHz)
            - channel_2_4ghz: Current 2.4 GHz channel
            - channel_5ghz: Current 5 GHz channel
            - channel_6ghz: Current 6 GHz channel (if available)
            - band_steering: Whether band steering is enabled
            - last_updated: Timestamp of last update

        Raises:
            InvalidCredentialsError: If not authenticated with Deco API
            APIConnectionError: If API request fails
        """
        # Check if cache is still valid
        if self._is_cache_valid_wifi_config():
            logger.debug("Returning cached WiFi config")
            return self._wifi_config_cache

        try:
            logger.info("Fetching fresh WiFi config from Deco API")
            raw_config = self.deco_client.get_wifi_settings()

            # Enrich WiFi config with formatted fields
            enriched_config = self._enrich_wifi_config(raw_config)

            # Update cache
            self._wifi_config_cache = enriched_config
            self._wifi_config_timestamp = datetime.now()

            logger.info("Retrieved and cached WiFi config")
            return enriched_config

        except InvalidCredentialsError as e:
            logger.error(f"Authentication failed: {e}")
            raise
        except APIConnectionError as e:
            logger.error(f"API connection error: {e}")
            raise

    @synchronized("_lock")
    def get_qos_settings(self) -> Dict[str, Any]:
        """
        Get QoS (Quality of Service) settings and per-device bandwidth allocation

        Returns:
            QoS settings dictionary containing:
            - qos_enabled: Whether QoS is enabled
            - devices: List of devices with QoS settings:
                - device_id/name: Device identifier
                - mac_address: MAC address
                - priority: Priority level (High/Normal/Low)
                - bandwidth_limit: Bandwidth limit in Mbps (or null if no limit)
                - connection_type: WiFi/Wired
            - total_bandwidth: Total available bandwidth in Mbps
            - last_updated: Timestamp of last update

        Raises:
            InvalidCredentialsError: If not authenticated with Deco API
            APIConnectionError: If API request fails
        """
        # Check if cache is still valid
        if self._is_cache_valid_qos():
            logger.debug("Returning cached QoS settings")
            return self._qos_cache

        try:
            logger.info("Fetching fresh QoS settings from Deco API")

            # Get connected clients to correlate with QoS settings
            clients = self.deco_client.get_client_list()

            # Build QoS data from clients (since Deco API may not have dedicated QoS endpoint)
            qos_data = self._build_qos_from_clients(clients)

            # Update cache
            self._qos_cache = qos_data
            self._qos_timestamp = datetime.now()

            logger.info("Retrieved and cached QoS settings")
            return qos_data

        except InvalidCredentialsError as e:
            logger.error(f"Authentication failed: {e}")
            raise
        except APIConnectionError as e:
            logger.error(f"API connection error: {e}")
            raise

    def _is_cache_valid_wifi_config(self) -> bool:
        """
        Check if WiFi config cache is still valid

        Returns:
            True if cache exists and is within TTL, False otherwise
        """
        if not self._wifi_config_cache or not self._wifi_config_timestamp:
            return False

        age = (datetime.now() - self._wifi_config_timestamp).total_seconds()
        is_valid = age < self.CACHE_TTL

        if is_valid:
            logger.debug(f"WiFi config cache is valid ({age:.1f}s old, TTL: {self.CACHE_TTL}s)")
        else:
            logger.debug(f"WiFi config cache expired ({age:.1f}s old, TTL: {self.CACHE_TTL}s)")

        return is_valid

    def _is_cache_valid_qos(self) -> bool:
        """
        Check if QoS cache is still valid

        Returns:
            True if cache exists and is within TTL, False otherwise
        """
        if not self._qos_cache or not self._qos_timestamp:
            return False

        age = (datetime.now() - self._qos_timestamp).total_seconds()
        is_valid = age < self.CACHE_TTL

        if is_valid:
            logger.debug(f"QoS cache is valid ({age:.1f}s old, TTL: {self.CACHE_TTL}s)")
        else:
            logger.debug(f"QoS cache expired ({age:.1f}s old, TTL: {self.CACHE_TTL}s)")

        return is_valid

    def _enrich_wifi_config(self, raw_config: Dict[str, Any]) -> Dict[str, Any]:
        """
        Enrich raw WiFi config data with formatted fields

        Args:
            raw_config: Raw WiFi config from Deco API

        Returns:
            Enriched WiFi config dictionary
        """
        # Local API shape: band2_4/band5_1/band6 -> host with base64 ssid
        # (tests/fixtures/deco_wlan_read.json).
        hosts = {}
        for band in WIFI_HOST_BAND_LABELS:
            band_data = raw_config.get(band)
            host = band_data.get("host") if isinstance(band_data, dict) else None
            if isinstance(host, dict):
                hosts[band] = host
        if hosts:
            return self._enrich_nested_wifi_config(raw_config, hosts)

        # Extract SSID(s)
        ssid = raw_config.get("ssid") or raw_config.get("SSID") or "Unknown"

        # Extract bands
        bands = []
        if raw_config.get("band_2_4ghz_enabled") or raw_config.get("is_2_4ghz") or "2.4" in str(raw_config.get("bands", "")):
            bands.append("2.4 GHz")
        if raw_config.get("band_5ghz_enabled") or raw_config.get("is_5ghz") or "5" in str(raw_config.get("bands", "")):
            bands.append("5 GHz")
        if raw_config.get("band_6ghz_enabled") or raw_config.get("is_6ghz") or "6" in str(raw_config.get("bands", "")):
            bands.append("6 GHz")

        # Default to common bands if not specified
        if not bands:
            bands = ["2.4 GHz", "5 GHz"]

        # Extract channel information
        channel_2_4ghz = raw_config.get("channel_2_4ghz") or raw_config.get("channel") or "Auto"
        channel_5ghz = raw_config.get("channel_5ghz") or raw_config.get("channel_5g") or "Auto"
        channel_6ghz = raw_config.get("channel_6ghz") or None

        # Extract band steering
        band_steering = raw_config.get("band_steering_enabled") or raw_config.get("band_steering") or False

        enriched_config = {
            "ssid": str(ssid),
            "bands": bands,
            "channel_2_4ghz": str(channel_2_4ghz),
            "channel_5ghz": str(channel_5ghz),
            "channel_6ghz": str(channel_6ghz) if channel_6ghz else None,
            "band_steering_enabled": bool(band_steering),
            "last_updated": datetime.now().isoformat(),
            "raw_data": raw_config,
        }

        return enriched_config

    def _enrich_nested_wifi_config(
        self, raw_config: Dict[str, Any], hosts: Dict[str, Dict[str, Any]]
    ) -> Dict[str, Any]:
        """Build the enriched WiFi config from the per-band host blocks."""
        ssid = next(
            (DecoClient._decode_alias(h["ssid"]) for h in hosts.values() if h.get("ssid")),
            "Unknown",
        )
        bands = [label for band, label in WIFI_HOST_BAND_LABELS.items() if hosts.get(band, {}).get("enable")]

        def channel(band: str) -> Optional[str]:
            if band not in hosts:
                return None
            return str(hosts[band].get("channel") or "Auto")

        return {
            "ssid": str(ssid),
            "bands": bands,
            "channel_2_4ghz": channel("band2_4") or "Auto",
            "channel_5ghz": channel("band5_1") or "Auto",
            "channel_6ghz": channel("band6"),
            # The wlan form has no band steering field.
            "band_steering_enabled": False,
            "last_updated": datetime.now().isoformat(),
            "raw_data": raw_config,
        }

    def _build_qos_from_clients(self, clients: List[Dict[str, Any]]) -> Dict[str, Any]:
        """
        Build QoS data from connected clients

        Args:
            clients: List of connected clients from Deco API

        Returns:
            QoS settings dictionary with per-device bandwidth info
        """
        devices = []

        for client in clients:
            device_entry = {
                "device_name": client.get("name") or client.get("clientName") or "Unknown",
                "mac_address": client.get("macAddress") or client.get("mac_address") or "Unknown",
                "priority": client.get("priority") or "Normal",
                "bandwidth_limit_mbps": client.get("bandwidth_limit") or client.get("bandwidth") or None,
                "connection_type": client.get("connectionType") or client.get("type") or "WiFi",
                "ip_address": client.get("ipAddress") or client.get("ip_address") or "Unknown",
            }
            devices.append(device_entry)

        qos_data = {
            "qos_enabled": True,
            "devices": devices,
            "total_devices": len(devices),
            "total_bandwidth_mbps": None,  # Not typically available from Deco API
            "last_updated": datetime.now().isoformat(),
            "raw_data": {"clients": clients},
        }

        return qos_data

    def update_wifi_config(
        self,
        ssid: Optional[str] = None,
        password: Optional[str] = None,
        band_steering: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """
        Change the SSID and/or password of every main WiFi band.

        Validates the input before contacting the router, then calls
        DecoClient.update_wifi_settings. Band steering can't be changed.
        The WiFi config cache is cleared after any write attempt.

        Returns:
            {"changed_bands": [...]} with the band keys that were written.

        Raises:
            WiFiConfigValidationError: Invalid input (band steering, nothing to change, bad SSID or password).
            WiFiUpdateNotSupportedError: The client can't write WiFi settings (cloud mode).
            InvalidCredentialsError / APIConnectionError: From the router.
        """
        if band_steering is not None:
            raise WiFiConfigValidationError(BAND_STEERING_UNSUPPORTED_MESSAGE)
        if ssid is None and password is None:
            raise WiFiConfigValidationError("Provide a new ssid and/or password")
        if ssid is not None and (not isinstance(ssid, str) or not 1 <= len(ssid.encode("utf-8")) <= 32):
            raise WiFiConfigValidationError("SSID must be 1 to 32 bytes")
        if password is not None and (
            not isinstance(password, str)
            or not 8 <= len(password) <= 63
            or not all(" " <= ch <= "~" for ch in password)
        ):
            raise WiFiConfigValidationError("Password must be 8 to 63 printable ASCII characters")

        try:
            changed_bands = self.deco_client.update_wifi_settings(ssid=ssid, password=password)
        except NotImplementedError as e:
            raise WiFiUpdateNotSupportedError(WIFI_UPDATE_UNSUPPORTED_MESSAGE) from e
        finally:
            self._wifi_config_cache = None
            self._wifi_config_timestamp = None

        return {"changed_bands": changed_bands}
