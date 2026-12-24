"""
Device Scanner Service for HomeSentinel
Implements ARP scanning, DHCP parsing, and device management
"""

import threading
import base64
import ipaddress
import subprocess
import re
import logging
import os
from typing import List, Optional, Dict
from dataclasses import dataclass
from datetime import datetime
import uuid
from services.synchronized import synchronized

logger = logging.getLogger(__name__)

# Scans a missing device stays online while a source that could see it is
# failing. Bounded, so a source that stays broken cannot hide departures.
SOURCE_FAILURE_GRACE_SCANS = 10


class _EventNotSaved(Exception):
    """Undoes a device change whose event or alert could not be written."""


@dataclass
class DeviceInfo:
    """Information about a discovered device"""
    mac_address: str
    ip_address: str
    hostname: Optional[str] = None
    vendor: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            'mac_address': self.mac_address,
            'ip_address': self.ip_address,
            'hostname': self.hostname,
            'vendor': self.vendor
        }


@dataclass
class DHCPLease:
    """DHCP lease information"""
    mac_address: str
    ip_address: str
    hostname: Optional[str] = None
    lease_start: Optional[datetime] = None
    lease_end: Optional[datetime] = None

    def to_dict(self) -> dict:
        return {
            'mac_address': self.mac_address,
            'ip_address': self.ip_address,
            'hostname': self.hostname,
            'lease_start': self.lease_start,
            'lease_end': self.lease_end
        }


class ARPScanner:
    """ARP Scanner for device discovery"""

    # Common vendor prefixes (partial list)
    VENDOR_MAP = {
        '00:00:00': 'XEROX',
        '00:00:0C': 'CISCO',
        '00:50:F2': 'MICROSOFT',
        '00:1A:A0': 'APPLE',
        'B8:27:EB': 'RASPBERRY PI',
        'DC:A6:32': 'RASPBERRY PI',
        'E4:5F:01': 'RASPBERRY PI',
        '08:00:27': 'VIRTUALBOX',
        '52:54:00': 'QEMU',
        '00:0C:29': 'VMWARE',
    }

    def __init__(self):
        self.has_arp_scan = self._check_arp_scan()
        self.has_nmap = self._check_nmap()
        logger.info(f"ARP Scanner initialized - arp-scan: {self.has_arp_scan}, nmap: {self.has_nmap}")

    def _check_arp_scan(self) -> bool:
        """Check if arp-scan is available"""
        try:
            result = subprocess.run(['which', 'arp-scan'], capture_output=True, timeout=2)
            return result.returncode == 0
        except Exception:
            return False

    def _check_nmap(self) -> bool:
        """Check if nmap is available"""
        try:
            result = subprocess.run(['which', 'nmap'], capture_output=True, timeout=2)
            return result.returncode == 0
        except Exception:
            return False

    def _get_vendor(self, mac_address: str) -> Optional[str]:
        """Get vendor name from MAC address prefix"""
        prefix = mac_address[:8].upper()
        for mac_prefix, vendor in self.VENDOR_MAP.items():
            if prefix.startswith(mac_prefix):
                return vendor
        return None

    def scan_subnet_with_arp_scan(self, subnet: str) -> List[DeviceInfo]:
        """Scan subnet using arp-scan"""
        devices = []
        try:
            # Try without sudo first (works if BPF permissions are set),
            # fall back to sudo (works if NOPASSWD sudo is configured).
            # Scan the configured subnet; `--` keeps it from being read as an option.
            cmd = ['arp-scan', '--', subnet]
            result = subprocess.run(cmd, capture_output=True, timeout=30, text=True)
            if result.returncode != 0 and 'Permission denied' in (result.stderr or ''):
                cmd = ['sudo', '-n', 'arp-scan', '--', subnet]
                result = subprocess.run(cmd, capture_output=True, timeout=30, text=True)

            if result.returncode != 0:
                logger.warning(f"arp-scan failed: {result.stderr}")
                return devices

            # Parse arp-scan output
            # Format: IP\tMAC\tVendor
            for line in result.stdout.split('\n'):
                if not line.strip() or line.startswith('Interface'):
                    continue

                parts = line.split('\t')
                if len(parts) >= 2:
                    ip = parts[0].strip()
                    mac = parts[1].strip().lower()

                    # Skip incomplete entries
                    if not ip or not mac or ip.startswith('---'):
                        continue

                    vendor = parts[2].strip() if len(parts) > 2 else self._get_vendor(mac)
                    device = DeviceInfo(
                        mac_address=mac,
                        ip_address=ip,
                        vendor=vendor
                    )
                    devices.append(device)
                    logger.debug(f"Discovered device: {ip} ({mac})")

        except subprocess.TimeoutExpired:
            logger.error("arp-scan timed out")
        except Exception as e:
            logger.error(f"Error scanning with arp-scan: {e}")

        return devices

    def _read_arp_table(self) -> Dict[str, str]:
        """Read the system ARP table to map IP -> MAC address"""
        arp_map = {}
        try:
            result = subprocess.run(['arp', '-a'], capture_output=True, timeout=10, text=True)
            if result.returncode != 0:
                logger.warning(f"arp -a failed: {result.stderr}")
                return arp_map

            if not result.stdout.strip():
                # 2026-10-13: Homebrew Python on macOS gets exit 0 and no output here
                # while other interpreters see the full table. Say so instead of
                # letting an empty scan look like an empty network.
                logger.warning("arp -a returned empty output (exit 0); ARP table unreadable by this process")
                return arp_map

            for line in result.stdout.split('\n'):
                # macOS format: ? (192.168.12.1) at 58:48:49:61:39:72 on en0 ...
                # Linux format:  ? (192.168.12.1) at 58:48:49:61:39:72 [ether] on eth0
                match = re.search(r'\(([\d.]+)\)\s+at\s+([\da-fA-F:]+)', line)
                if match:
                    ip = match.group(1)
                    mac = match.group(2).lower()
                    # Skip incomplete, broadcast, and multicast
                    if mac != '(incomplete)' and mac != 'ff:ff:ff:ff:ff:ff':
                        # Normalize MAC to always use 2-digit hex octets
                        parts = mac.split(':')
                        mac = ':'.join(p.zfill(2) for p in parts)
                        arp_map[ip] = mac

        except Exception as e:
            logger.error(f"Error reading ARP table: {e}")

        return arp_map

    def scan_subnet_with_nmap(self, subnet: str) -> List[DeviceInfo]:
        """Scan subnet using nmap, then resolve MACs from ARP table"""
        devices = []
        try:
            # Use nmap -sn for ping scan (triggers ARP resolution)
            cmd = ['nmap', '-sn', '-oG', '-', '--', subnet]
            result = subprocess.run(cmd, capture_output=True, timeout=120, text=True)

            if result.returncode != 0 and result.returncode != 1:
                logger.warning(f"nmap scan had issues: {result.stderr}")

            # Collect discovered IPs and hostnames
            discovered = []
            for line in result.stdout.split('\n'):
                if line.startswith('Host:'):
                    match = re.search(r'Host:\s+([\d.]+)', line)
                    if match:
                        ip = match.group(1)
                        hostname_match = re.search(r'\((.*?)\)', line)
                        hostname = hostname_match.group(1) if hostname_match else None
                        discovered.append((ip, hostname))

            # Now read the ARP table to get real MAC addresses
            arp_map = self._read_arp_table()

            for ip, hostname in discovered:
                mac = arp_map.get(ip)
                if not mac:
                    logger.debug(f"No MAC in ARP table for {ip}, skipping")
                    continue

                vendor = self._get_vendor(mac)
                device = DeviceInfo(
                    mac_address=mac,
                    ip_address=ip,
                    hostname=hostname,
                    vendor=vendor
                )
                devices.append(device)
                logger.debug(f"Discovered device: {ip} ({mac})")

        except subprocess.TimeoutExpired:
            logger.error("nmap scan timed out")
        except Exception as e:
            logger.error(f"Error scanning with nmap: {e}")

        return devices

    def scan_arp_table_only(self) -> List[DeviceInfo]:
        """Scan using just the ARP table (no nmap/arp-scan needed)"""
        devices = []
        arp_map = self._read_arp_table()

        for ip, mac in arp_map.items():
            vendor = self._get_vendor(mac)
            device = DeviceInfo(
                mac_address=mac,
                ip_address=ip,
                vendor=vendor
            )
            devices.append(device)
            logger.debug(f"ARP table device: {ip} ({mac})")

        return devices

    def scan_subnet(self, subnet: str) -> List[DeviceInfo]:
        """Scan a subnet for devices (/24 CIDR notation).

        # 2026-03-09: Changed to always merge ARP table entries into scan results.
        # Previously ARP table was fallback-only (only when nmap found zero devices).
        # nmap ping scan misses many IoT devices that don't respond to ICMP/TCP probes,
        # but those devices still appear in the ARP table from recent L2 traffic.
        """
        logger.info(f"Starting subnet scan: {subnet}")

        # Validate subnet format; scanners get the canonical CIDR form
        normalized = self._normalize_subnet(subnet)
        if normalized is None:
            logger.error(f"Invalid subnet format: {subnet}")
            return []
        subnet = normalized

        devices = []

        # Try arp-scan first, then nmap, then ARP table alone
        if self.has_arp_scan:
            devices = self.scan_subnet_with_arp_scan(subnet)
        elif self.has_nmap:
            devices = self.scan_subnet_with_nmap(subnet)

        # Always supplement with ARP table entries (catches devices that didn't
        # respond to nmap probes but have recent ARP cache entries from L2 traffic)
        seen_macs = {d.mac_address for d in devices}
        arp_devices = self.scan_arp_table_only()
        added_from_arp = 0
        for arp_dev in arp_devices:
            if arp_dev.mac_address not in seen_macs:
                devices.append(arp_dev)
                seen_macs.add(arp_dev.mac_address)
                added_from_arp += 1

        if added_from_arp:
            logger.info(f"ARP table supplement added {added_from_arp} devices not found by scan")

        logger.info(f"Scan completed, found {len(devices)} devices")
        return devices

    def _normalize_subnet(self, subnet: str) -> Optional[str]:
        """Return subnet as a canonical IPv4 CIDR string (e.g. 192.168.1.0/24), or None.

        The value is passed to arp-scan/nmap, so anything else (option-like
        strings, interface names, IPv6) is rejected.
        """
        try:
            network = ipaddress.ip_network(subnet, strict=False)
        except (TypeError, ValueError):
            return None
        if network.version != 4:
            return None
        return network.with_prefixlen

    def _validate_subnet(self, subnet: str) -> bool:
        """Validate subnet format (IPv4 CIDR or single IPv4 address)."""
        return self._normalize_subnet(subnet) is not None


class DHCPParser:
    """DHCP Lease Parser

    Parses ISC DHCP lease files to extract device information.
    Supports Linux, macOS, and other Unix-like systems.
    """

    # List of DHCP lease file paths to try, in order of preference
    DHCP_PATHS = [
        '/var/lib/dhcp/dhclient.leases',      # Linux (dhclient)
        '/var/db/dhcpd.leases',               # macOS
        '/var/lib/dhcp/dhcpd.leases',         # Linux (ISC DHCP server)
        '/var/lib/isc-dhcp-server/dhcpd.leases',  # Linux (ISC DHCP server alt)
        '/var/lib/dhcpd/dhcpd.leases',        # Linux (dhcpd)
        '/etc/dhcp/dhcpd.leases',             # Some systems
    ]

    def __init__(self):
        self.dhcp_path = self._find_dhcp_file()
        if self.dhcp_path:
            logger.info(f"Found DHCP lease file: {self.dhcp_path}")
        else:
            logger.debug("DHCP lease file not found in standard locations")

    def _find_dhcp_file(self) -> Optional[str]:
        """Find DHCP lease file by trying standard paths"""
        for path in self.DHCP_PATHS:
            if os.path.exists(path):
                try:
                    # Verify file is readable
                    with open(path, 'r') as f:
                        f.read(1)
                    return path
                except (PermissionError, IOError):
                    logger.debug(f"DHCP file found but not readable: {path}")
                    continue
        return None

    @staticmethod
    def normalize_mac(mac_address: str) -> str:
        """Normalize MAC address to AA:BB:CC:DD:EE:FF format

        Handles various formats:
        - aa:bb:cc:dd:ee:ff (standard)
        - aa-bb-cc-dd-ee-ff (hyphen separated)
        - aabbccddeeff (no separator)
        """
        if not mac_address:
            return ""

        # Remove common separators
        mac_clean = mac_address.lower().replace("-", "").replace(":", "").replace(" ", "")

        # Validate length (should be 12 hex characters)
        if len(mac_clean) != 12 or not all(c in "0123456789abcdef" for c in mac_clean):
            logger.debug(f"Invalid MAC address format: {mac_address}")
            return ""

        # Format as AA:BB:CC:DD:EE:FF
        return ":".join(mac_clean[i:i+2] for i in range(0, 12, 2))

    def parse_dhcp_leases(self) -> List[Dict]:
        """Parse DHCP lease file and extract device information

        Returns a list of dicts with keys: mac, ip, hostname
        Each dict represents a device discovered via DHCP leases.

        Returns empty list if:
        - No lease file found
        - File cannot be read
        - No valid leases parsed
        """
        leases = []

        if not self.dhcp_path or not os.path.exists(self.dhcp_path):
            logger.debug("DHCP lease file not accessible")
            return leases

        try:
            with open(self.dhcp_path, 'r') as f:
                content = f.read()

            # Parse lease entries
            # ISC DHCP format: lease 192.168.1.100 { hardware ethernet aa:bb:cc:dd:ee:ff; ... }
            lease_pattern = r'lease\s+([\d.]+)\s*\{([^}]*)\}'

            for match in re.finditer(lease_pattern, content):
                ip = match.group(1)
                lease_block = match.group(2)

                # Extract MAC address (required)
                # Matches: aa:bb:cc:dd:ee:ff, aa-bb-cc-dd-ee-ff, aabbccddeeff
                mac_match = re.search(r'hardware\s+ethernet\s+([\da-f:\-]+)', lease_block, re.IGNORECASE)
                mac_raw = mac_match.group(1) if mac_match else None

                if not mac_raw:
                    logger.debug(f"Lease {ip} has no MAC address, skipping")
                    continue

                # Normalize MAC
                mac = self.normalize_mac(mac_raw)
                if not mac:
                    logger.debug(f"Failed to normalize MAC {mac_raw} for lease {ip}")
                    continue

                # Extract hostname if present (optional)
                hostname_match = re.search(r'client-hostname\s+"([^"]+)"', lease_block, re.IGNORECASE)
                hostname = hostname_match.group(1) if hostname_match else None

                lease_dict = {
                    'mac': mac,
                    'ip': ip,
                    'hostname': hostname
                }
                leases.append(lease_dict)
                logger.debug(f"Parsed DHCP lease: {ip} ({mac})" + (f" hostname={hostname}" if hostname else ""))

        except PermissionError:
            logger.warning(f"Permission denied reading DHCP file: {self.dhcp_path}")
        except Exception as e:
            logger.error(f"Error parsing DHCP leases: {e}")

        return leases

    def parse_leases(self) -> List[DHCPLease]:
        """Parse DHCP lease file (legacy method for backward compatibility)

        Returns DHCPLease objects instead of dicts.
        """
        leases = []

        if not self.dhcp_path or not os.path.exists(self.dhcp_path):
            logger.warning("DHCP lease file not accessible")
            return leases

        try:
            with open(self.dhcp_path, 'r') as f:
                content = f.read()

            # Parse lease entries
            lease_pattern = r'lease\s+([\d.]+)\s*\{([^}]*)\}'
            for match in re.finditer(lease_pattern, content):
                ip = match.group(1)
                lease_block = match.group(2)

                # Extract MAC address (supports colon, hyphen, and no separator formats)
                mac_match = re.search(r'hardware\s+ethernet\s+([\da-f:\-]+)', lease_block)
                mac = mac_match.group(1).lower() if mac_match else None

                if not mac:
                    continue

                # Extract hostname if present
                hostname_match = re.search(r'client-hostname\s+"([^"]+)"', lease_block)
                hostname = hostname_match.group(1) if hostname_match else None

                # Extract dates
                starts_match = re.search(r'starts\s+\d+\s+([\d/:]+)', lease_block)
                ends_match = re.search(r'ends\s+\d+\s+([\d/:]+)', lease_block)

                lease = DHCPLease(
                    mac_address=mac,
                    ip_address=ip,
                    hostname=hostname,
                    lease_start=starts_match.group(1) if starts_match else None,
                    lease_end=ends_match.group(1) if ends_match else None
                )
                leases.append(lease)
                logger.debug(f"Parsed lease: {ip} ({mac})")

        except PermissionError:
            logger.warning(f"Permission denied reading DHCP file: {self.dhcp_path}")
        except Exception as e:
            logger.error(f"Error parsing DHCP leases: {e}")

        return leases


class NetworkDeviceService:
    """Service for managing network devices"""

    def __init__(self, db):
        self.db = db
        from db import NetworkDeviceRepository, PollingConfigRepository
        from services.oui_service import OUIService
        self.device_repo = NetworkDeviceRepository(db)
        self.config_repo = PollingConfigRepository(db)
        self.oui_service = OUIService()
        self.arp_scanner = ARPScanner()
        self.dhcp_parser = DHCPParser()
        self._scan_lock = threading.Lock()  # manual and background scans
        self._deco_client = None  # Set via set_deco_client() for Deco online status
        self._deco_node_macs_cache: set = set()  # 2026-03-14: Cache node MACs — reuse if API fails
        self._event_service = None  # Set via set_event_service() for event creation
        self._network_source = None  # Set via set_network_source(): Chester snapshot provider
        self._deco_master_mac: Optional[str] = None  # Deco endpoint follows this node's IP
        self._seen_by: Dict[str, set] = {}  # MAC -> sources that saw it last
        self._held_scans: Dict[str, int] = {}  # MAC -> scans kept online despite being missed

    def set_network_source(self, source):
        """Set the Chester snapshot source (authoritative IP, presence and reservations).
        2026-10-13: The router is the DHCP server, so it knows every MAC's real IP
        even when the local ARP cache is empty or stale.
        """
        self._network_source = source

    def _take_network_snapshot(self):
        """Return a NetworkSnapshot, or None when no source is set or it fails."""
        if self._network_source is None:
            return None
        try:
            return self._network_source.snapshot()
        except Exception as e:
            logger.warning(f"Chester snapshot failed, falling back to local scan only: {e}")
            return None

    @staticmethod
    def _normalize_node_mac(raw_mac: str) -> Optional[str]:
        clean = (raw_mac or "").lower().replace("-", "").replace(":", "").replace(" ", "")
        if len(clean) != 12:
            return None
        return ":".join(clean[i:i + 2] for i in range(0, 12, 2))

    def _remember_deco_master(self, nodes) -> None:
        """Remember which Deco node is the master so its endpoint can follow its IP."""
        for node in nodes:
            if node.get("role") == "master":
                mac = self._normalize_node_mac(node.get("mac", "") or node.get("deviceMac", ""))
                if mac:
                    self._deco_master_mac = mac

    def _persist_deco_endpoint(self, endpoint: str) -> None:
        """Store the new Deco local endpoint so it survives a restart."""
        from utils import load_encrypted_setting, store_encrypted_setting
        try:
            with self.db.write_connection() as conn:
                creds = load_encrypted_setting(conn, "deco_credentials")
                if not creds:
                    return
                creds["local_endpoint"] = endpoint
                store_encrypted_setting(conn, "deco_credentials", creds)
        except Exception as e:
            logger.warning(f"Could not persist Deco endpoint {endpoint}: {e}")

    def _reconcile_deco_endpoint(self, snapshot) -> None:
        """Point the Deco client at the master node's current IP.
        2026-10-13: Node IPs moved while HomeSentinel kept the old address, so every
        Deco call timed out. The router knows where the master is now.
        """
        if not self._deco_client or not self._deco_master_mac:
            return
        # No address means the owner wants no local login, so there is none to follow.
        if not self._deco_client.local_endpoint:
            return
        current_ips = snapshot.ip_hints()
        current_ips.update({m: n.ip for m, n in snapshot.online_neighbors().items()})
        master_ip = current_ips.get(self._deco_master_mac)
        if not master_ip:
            return

        from urllib.parse import urlparse
        old = urlparse(self._deco_client.local_endpoint)
        if old.hostname == master_ip:
            return
        new_endpoint = f"{old.scheme or 'http'}://{master_ip}" + (f":{old.port}" if old.port else "")
        logger.info(f"Deco master moved: endpoint {self._deco_client.local_endpoint} -> {new_endpoint}")
        self._deco_client.local_endpoint = new_endpoint
        if not getattr(self._deco_client, "use_cloud", False):
            self._deco_client.active_endpoint = new_endpoint
        self._persist_deco_endpoint(new_endpoint)

    def _update_deco_node_endpoints(self, snapshot) -> None:
        """Give the Deco client the router's current IP for every Deco node it knows.
        2026-10-13: Newer nodes only serve client lists when asked directly, so the
        client needs each node's address, and those addresses move."""
        if not self._deco_client or not self._deco_node_macs_cache:
            return
        current_ips = snapshot.ip_hints()
        current_ips.update({m: n.ip for m, n in snapshot.online_neighbors().items()})
        endpoints = {mac: current_ips[mac] for mac in self._deco_node_macs_cache if mac in current_ips}
        if endpoints and hasattr(self._deco_client, "set_node_endpoints"):
            self._deco_client.set_node_endpoints(endpoints)

    def _apply_chester_snapshot(self, merged: dict, snapshot, subnet: str) -> dict:
        """Make the Chester's view authoritative for LAN devices.

        Entries on the subnet that the router does not confirm are dropped, and
        every device the router sees is added with the router's IP. Hostnames from
        the router are not used: they would overwrite user-set friendly names.
        """
        import ipaddress
        try:
            network = ipaddress.ip_network(subnet, strict=False)
        except ValueError:
            network = None

        online = snapshot.online_neighbors()
        result = {}
        for mac, info in merged.items():
            on_lan = network is not None and info.get('ip') and ipaddress.ip_address(info['ip']) in network
            if on_lan and info['mac'] not in online:
                continue
            result[mac] = info
        for mac, neighbor in online.items():
            existing = result.get(mac)
            if existing:
                existing['ip'] = neighbor.ip
            else:
                result[mac] = {'mac': mac, 'ip': neighbor.ip, 'hostname': None, 'source': 'chester'}
        return result

    def _sync_ips_and_reservations(self, snapshot) -> None:
        """Correct IPs of devices that are not currently present, and mirror router
        reservations into the static/DHCP flags. The router is the source of truth."""
        online = snapshot.online_neighbors()
        for mac, ip in snapshot.ip_hints().items():
            if mac in online:
                continue
            device = self.get_device_by_mac(mac)
            if device and device.get('current_ip') != ip:
                self.device_repo.update_current_ip(device['device_id'], ip)
                logger.info(f"Corrected IP for offline device {mac}: {device.get('current_ip')} -> {ip}")

        reserved = {r.mac: r.ip for r in snapshot.reservations}
        for mac, ip in reserved.items():
            device = self.get_device_by_mac(mac)
            if device and (not device.get('static_ip_enabled') or device.get('reserved_ip') != ip):
                self.device_repo.set_static_ip_reservation(mac, True, ip)
        if reserved:  # never clear flags from an empty or unparsed reservation list
            for device in self.list_devices():
                if device.get('static_ip_enabled') and device['mac_address'] not in reserved:
                    self.device_repo.set_static_ip_reservation(device['mac_address'], False, None)

    def set_deco_client(self, deco_client):
        """Set the Deco client for supplementary online status detection.
        # 2026-03-09: The Deco router is the DHCP server/gateway, so it has the
        # most complete view of connected devices. We use its client list to
        # supplement the ARP scan — if either source says a device is on, it's on.
        """
        self._deco_client = deco_client
        # 2026-03-14: Pre-populate node MAC cache via get_topology_local() which
        # handles locking and fresh temp client — avoids session race at startup.
        try:
            topology = deco_client.get_topology_local()
            self._remember_deco_master(topology.get("nodes", []))
            for node in topology.get("nodes", []):
                raw_mac = node.get("mac", "") or node.get("deviceMac", "")
                mac_clean = raw_mac.lower().replace("-", "").replace(":", "")
                if len(mac_clean) == 12:
                    self._deco_node_macs_cache.add(":".join(mac_clean[i:i+2] for i in range(0, 12, 2)))
            if self._deco_node_macs_cache:
                logger.info(f"Pre-loaded {len(self._deco_node_macs_cache)} Deco node MACs into cache")
        except Exception as e:
            logger.debug(f"Could not pre-load Deco node MACs: {e}")

    def set_event_service(self, event_service):
        """Set the event service for recording device state transitions.
        2026-03-14: Enables event and alert creation when devices come online/offline.
        """
        self._event_service = event_service

    def create_or_update_device(self, mac_address: str, ip_address: Optional[str] = None) -> dict:
        """Create or update a network device"""
        # Generate device ID from MAC address
        device_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, mac_address))

        return self.device_repo.create_or_update(device_id, mac_address, ip_address)

    def _record_device_event(self, device_id: str, event_type: str, description: str = None) -> bool:
        """Record a device event if event service is available.
        2026-03-14: Creates events and alerts for device state transitions.
        """
        if not self._event_service:
            return True

        try:
            # Record the event
            event_id = self._event_service.record_event(
                device_id=device_id,
                event_type=event_type,
                description=description
            )

            # Create alert for certain event types
            if event_type == 'new_device':
                alert_type = 'new_device'
                self._event_service.create_alert(
                    device_id=device_id,
                    event_id=event_id,
                    alert_type=alert_type
                )
                logger.info(f"New device alert created: {device_id}")
            elif event_type == 'disconnected':
                alert_type = 'device_offline'
                self._event_service.create_alert(
                    device_id=device_id,
                    event_id=event_id,
                    alert_type=alert_type
                )
                logger.info(f"Device offline alert created: {device_id}")

        except Exception as e:
            logger.warning(f"Failed to record device event: {e}")
            return False
        return True

    def _see_device(self, mac: str, ip: Optional[str], source: str,
                    hostname: Optional[str] = None) -> tuple:
        """Save a device a source reported, and record it as new or returning.

        Every source goes through here, because saving the device sets it online
        and a later pass can no longer tell that it was offline.
        Returns (device, is_new), or (None, False) if it could not be saved.
        """
        previous = self.get_device_by_mac(mac)
        # The device is saved together with its event and alert. If either
        # write fails nothing is kept, so the next scan sees the change again.
        try:
            with self.db.transaction():
                device = self.create_or_update_device(mac, ip)
                event_type = None
                if previous is None:
                    vendor = self.oui_service.lookup_vendor(mac)
                    if vendor and vendor != "Unknown Vendor":
                        self.device_repo.update_device_metadata(device['device_id'], vendor_name=vendor)
                    event_type = 'new_device'
                    description = f"New device discovered ({source}): {mac}"
                    if ip:
                        description += f" ({ip})"
                    if hostname:
                        description += f" [{hostname}]"
                elif previous.get('status') == 'offline':
                    event_type = 'connected'
                    description = f"Device came online (was {previous.get('friendly_name') or mac})"
                if event_type and not self._record_device_event(device['device_id'], event_type, description):
                    raise _EventNotSaved
        except _EventNotSaved:
            return None, False
        return device, previous is None

    def _set_scanned_name(self, device: dict, hostname: Optional[str], name: Optional[str]) -> None:
        """Keep the scanned hostname, and name the device only if it has no name."""
        current = self.get_device(device['device_id'])
        changes = {}
        if hostname and hostname != current.get('hostname'):
            changes['hostname'] = hostname
        if name and not current.get('friendly_name'):
            changes['friendly_name'] = name
        if changes:
            self.device_repo.update_device_metadata(current['device_id'], **changes)

    def _keep_online(self, mac: str, failed: set) -> bool:
        """True while a missed device may only be missing because a source failed."""
        seen_by = self._seen_by.get(mac)  # unknown after a restart
        if not failed or (seen_by and not seen_by & failed):
            return False
        self._held_scans[mac] = self._held_scans.get(mac, 0) + 1
        return self._held_scans[mac] < SOURCE_FAILURE_GRACE_SCANS

    def get_device(self, device_id: str) -> Optional[dict]:
        """Get device by ID"""
        return self.device_repo.get_by_id(device_id)

    def get_device_by_mac(self, mac_address: str) -> Optional[dict]:
        """Get device by MAC address"""
        return self.device_repo.get_by_mac(mac_address)

    def list_devices(self) -> List[dict]:
        """List all devices"""
        return self.device_repo.list_all()

    def list_online_devices(self) -> List[dict]:
        """List online devices"""
        return self.device_repo.list_by_status('online')

    def list_offline_devices(self) -> List[dict]:
        """List offline devices"""
        return self.device_repo.list_by_status('offline')

    def mark_offline(self, device_id: str) -> Optional[dict]:
        """Mark device as offline"""
        return self.device_repo.mark_offline(device_id)

    def mark_online(self, device_id: str) -> Optional[dict]:
        """Mark device as online"""
        return self.device_repo.mark_online(device_id)

    def _merge_arp_and_dhcp(self, arp_devices: List[DeviceInfo], dhcp_leases: List[Dict]) -> dict:
        """Merge ARP scan results with DHCP lease data

        Precedence rules:
        - ARP data takes priority (more current)
        - DHCP enriches missing fields (hostname, IP if ARP has none)
        - DHCP-only devices are included (devices in DHCP but not ARP)

        Returns dict mapping normalized MAC -> {mac, ip, hostname, source}
        """
        merged = {}

        # Start with ARP devices (higher priority)
        for arp_dev in arp_devices:
            mac_normalized = self.dhcp_parser.normalize_mac(arp_dev.mac_address)
            if not mac_normalized:
                logger.warning(f"Failed to normalize ARP MAC: {arp_dev.mac_address}")
                continue

            merged[mac_normalized] = {
                'mac': mac_normalized,
                'ip': arp_dev.ip_address,
                'hostname': arp_dev.hostname,
                'source': 'arp'
            }

        # Enrich with DHCP data
        for dhcp_lease in dhcp_leases:
            mac = dhcp_lease.get('mac', '')
            if not mac:
                continue

            if mac in merged:
                # Enhance ARP entry with DHCP hostname if ARP has none
                if not merged[mac]['hostname'] and dhcp_lease.get('hostname'):
                    merged[mac]['hostname'] = dhcp_lease['hostname']
                    logger.debug(f"Enriched {mac} hostname from DHCP: {dhcp_lease['hostname']}")
                # Keep ARP IP as primary (it's more current)
            else:
                # New device found only in DHCP
                merged[mac] = {
                    'mac': mac,
                    'ip': dhcp_lease.get('ip', ''),
                    'hostname': dhcp_lease.get('hostname'),
                    'source': 'dhcp'
                }
                logger.info(f"New device from DHCP only: {mac} ({dhcp_lease.get('ip')})")

        logger.info(f"Merged devices: {len(merged)} total ({len(arp_devices)} from ARP, "
                    f"{sum(1 for d in merged.values() if d['source'] == 'dhcp')} DHCP-only)")

        return merged

    @synchronized("_scan_lock")
    def scan_and_update(self, subnet: str) -> dict:
        """Scan subnet and update device database with ARP + DHCP merge.

        # 2026-03-14 (AI-292): Now merges DHCP lease data with ARP results.
        # - ARP devices (more current) take priority
        # - DHCP enriches missing hostnames
        # - DHCP-only devices are persisted
        # - All devices go through event detection

        # 2026-03-09: Merges Deco client list as supplementary online source.
        # If either ARP scan or Deco says a device is online, it's online.
        """
        start_time = datetime.utcnow()
        scan_results = {
            'devices_found': 0,
            'devices_added': 0,
            'devices_updated': 0,
            'devices_offline': 0,
            'deco_online': 0,
            'dhcp_devices': 0,
            'timestamp': start_time.isoformat(),
            'scan_time_seconds': 0
        }

        try:
            # ──────────────────────────────────────────────────────────────────
            # Step 1: Scan for devices via ARP/nmap
            # ──────────────────────────────────────────────────────────────────
            discovered_devices = self.arp_scanner.scan_subnet(subnet)

            # ──────────────────────────────────────────────────────────────────
            # Step 2: Parse DHCP leases
            # ──────────────────────────────────────────────────────────────────
            dhcp_leases = self.dhcp_parser.parse_dhcp_leases()
            scan_results['dhcp_devices'] = len(dhcp_leases)

            # ──────────────────────────────────────────────────────────────────
            # Step 3: Merge ARP + DHCP data
            # ──────────────────────────────────────────────────────────────────
            merged_devices = self._merge_arp_and_dhcp(discovered_devices, dhcp_leases)

            # 2026-10-13: The Chester's neighbor table and reservations are authoritative.
            snapshot = self._take_network_snapshot()
            if snapshot is not None:
                merged_devices = self._apply_chester_snapshot(merged_devices, snapshot, subnet)
                self._reconcile_deco_endpoint(snapshot)
                self._update_deco_node_endpoints(snapshot)
            scan_results['devices_found'] = len(merged_devices)

            # Which sources saw each online MAC, and which sources failed.
            seen: Dict[str, set] = {}
            failed = set()
            if not discovered_devices:
                failed.add('local')
            if self._network_source is not None and snapshot is None:
                failed.add('chester')
            router_online = snapshot.online_neighbors() if snapshot is not None else {}

            # ──────────────────────────────────────────────────────────────────
            # Step 4: Persist merged devices to database
            # ──────────────────────────────────────────────────────────────────
            for mac, merged_device_info in merged_devices.items():
                mac_address = merged_device_info['mac']
                ip_address = merged_device_info['ip']
                hostname = merged_device_info['hostname']
                source = merged_device_info['source']

                device, is_new = self._see_device(mac_address, ip_address, source, hostname)
                if device:
                    self._set_scanned_name(device, hostname, hostname)
                    scan_results['devices_added' if is_new else 'devices_updated'] += 1
                seen.setdefault(mac_address, set()).add(
                    'chester' if source == 'chester' else 'local'
                )
                if mac_address in router_online:
                    seen[mac_address].add('chester')

            if snapshot is not None:
                self._sync_ips_and_reservations(snapshot)

            # ── Deco client list supplement ──────────────────────────────────
            # The Deco router (DHCP server/gateway) knows every connected client.
            # Devices that don't respond to ARP/nmap probes but are connected
            # to WiFi or Ethernet will appear here.
            if self._deco_client:
                try:
                    deco_clients = self._deco_client.get_client_list_local()
                    if not deco_clients:  # a working mesh always has a client
                        failed.add('deco')
                    for client in deco_clients:
                        # 2026-03-15: Skip clients the Deco itself reports as offline.
                        # The Deco keeps recently-disconnected clients in its table with
                        # online=False. Without this check, they'd be kept "online" in
                        # HomeSentinel until the Deco ages them out (can be many minutes).
                        if not client.get("online", True):
                            continue
                        client_mac_raw = client.get("mac", "") or client.get("macAddress", "")
                        client_ip = client.get("ip", "") or client.get("ipAddress", "")
                        if not client_mac_raw:
                            continue
                        # Normalize MAC to aa:bb:cc:dd:ee:ff
                        mac_clean = client_mac_raw.lower().replace("-", "").replace(":", "").replace(" ", "")
                        if len(mac_clean) != 12:
                            continue
                        normalized_mac = ":".join(mac_clean[i:i+2] for i in range(0, 12, 2))

                        # Extract Deco client name (e.g., "Living room Echo")
                        deco_name = client.get("name", "")
                        # Skip generic/unhelpful names
                        if deco_name in ("network device", "iot_device", ""):
                            deco_name = ""

                        if normalized_mac not in seen:
                            # Device is on Deco but not found by ARP scan — mark it online
                            existing = self.get_device_by_mac(normalized_mac) or {}
                            device, is_new = self._see_device(
                                normalized_mac, client_ip or existing.get('current_ip'), 'deco'
                            )
                            if device:
                                self._set_scanned_name(device, None, deco_name)
                            if is_new:
                                scan_results['devices_added'] += 1
                            scan_results['deco_online'] += 1
                        else:
                            # Device was found by ARP scan — still sync Deco name if missing
                            existing = self.get_device_by_mac(normalized_mac)
                            if existing:
                                self._set_scanned_name(existing, None, deco_name)
                        seen.setdefault(normalized_mac, set()).add('deco')

                    logger.info(f"Deco supplement: {scan_results['deco_online']} additional devices marked online")
                except Exception as e:
                    failed.add('deco')
                    logger.warning(f"Deco client list supplement failed: {e}")

                # 2026-03-10: Also mark Deco node MACs as online — they're routers, not clients,
                # so they never appear in the client list but they are definitely online.
                # 2026-03-14: Use get_topology_local() which already handles _local_api_lock +
                # fresh temp client + 60s cache, avoiding yet another competing Deco session.
                try:
                    topology = self._deco_client.get_topology_local()
                    self._remember_deco_master(topology.get("nodes", []))
                    fresh_macs = set()
                    for node in topology.get("nodes", []):
                        node_mac_raw = node.get("mac", "") or node.get("deviceMac", "")
                        if not node_mac_raw:
                            continue
                        mac_clean = node_mac_raw.lower().replace("-", "").replace(":", "").replace(" ", "")
                        if len(mac_clean) != 12:
                            continue
                        fresh_macs.add(":".join(mac_clean[i:i+2] for i in range(0, 12, 2)))
                    # Update persistent cache if we got a non-empty result
                    if fresh_macs:
                        self._deco_node_macs_cache = fresh_macs
                    # Always add to online_macs — use cached MACs if topology returned nothing
                    node_macs_to_use = fresh_macs or self._deco_node_macs_cache
                    if not fresh_macs:
                        failed.add('deco')
                    for node_mac in node_macs_to_use:
                        seen.setdefault(node_mac, set()).add('deco')
                    logger.info(f"Deco node MACs added to online set: {len(node_macs_to_use)} nodes")

                    # Sync Deco node names to network_devices.friendly_name
                    for node in topology.get("nodes", []):
                        node_mac_raw = node.get("mac", "") or node.get("deviceMac", "")
                        if not node_mac_raw:
                            continue
                        mac_clean = node_mac_raw.lower().replace("-", "").replace(":", "").replace(" ", "")
                        if len(mac_clean) != 12:
                            continue
                        normalized = ":".join(mac_clean[i:i+2] for i in range(0, 12, 2))
                        # Decode base64 nickname (custom_nickname or nickname)
                        raw_nick = node.get("custom_nickname") or node.get("nickname") or ""
                        try:
                            node_name = base64.b64decode(raw_nick).decode("utf-8") if raw_nick else ""
                        except Exception:
                            node_name = raw_nick  # already decoded
                        if not node_name:
                            continue
                        existing = self.get_device_by_mac(normalized)
                        if existing and not existing.get("friendly_name"):
                            self.device_repo.update_device_metadata(
                                existing["device_id"], friendly_name=node_name
                            )
                            logger.info(f"Synced Deco node name '{node_name}' to device {normalized}")
                except Exception as e:
                    failed.add('deco')
                    logger.debug(f"Failed to fetch Deco node MACs for online set: {e}")

            # 2026-03-11: Also check Chester 5G router reachability — it's the gateway
            # (upstream of Deco) so it never appears in the Deco client list.
            try:
                from routes.chester import chester_service as _chester_svc
                if _chester_svc:
                    chester_status = _chester_svc.get_router_status()
                    if not (chester_status and chester_status.get("board")):
                        failed.add('router')
                    if chester_status and chester_status.get("board"):
                        # Chester is responding — find its MAC from DB or known value
                        chester_mac_raw = chester_status["board"].get("mac", "")
                        if chester_mac_raw:
                            mac_clean = chester_mac_raw.lower().replace("-", "").replace(":", "").replace(" ", "")
                            if len(mac_clean) == 12:
                                chester_mac = ":".join(mac_clean[i:i+2] for i in range(0, 12, 2))
                                # Also update IP and last_seen
                                chester_ip = chester_status.get("ipv4_addr") or "192.168.12.1"
                                self._see_device(chester_mac, chester_ip, 'chester')
                                seen.setdefault(chester_mac, set()).add('router')
                                logger.info(f"Chester 5G router confirmed online: {chester_mac}")
            except Exception as e:
                failed.add('router')
                logger.debug(f"Chester reachability check failed: {e}")

            if router_online:
                failed.discard('local')  # the router's table covers what ARP missed
            online_macs = set(seen)
            scan_results['devices_found'] = len(online_macs)
            for mac, sources in seen.items():
                self._seen_by[mac] = sources
                self._held_scans.pop(mac, None)

            # 2026-03-14: Detect state transitions and create events
            # Track devices that came online vs were already online
            # 2026-10-13: If no source saw a single device (the gateway alone should
            # always appear), the scan failed. Do not read that as "everyone left".
            skip_transitions = not online_macs
            if skip_transitions:
                scan_results['warning'] = (
                    "No scan source returned any device; skipped online/offline updates"
                )
                logger.warning(scan_results['warning'])
            all_online = [] if skip_transitions else self.list_online_devices()
            devices_now_offline = []

            for device in all_online:
                if device['mac_address'] not in online_macs:
                    if self._keep_online(device['mac_address'], failed):
                        continue
                    # Event, alert and status are saved together: if one fails,
                    # the device stays online and the next scan tries again.
                    try:
                        with self.db.transaction():
                            if not self._record_device_event(
                                device['device_id'],
                                'disconnected',
                                f"Device went offline (was {device.get('friendly_name') or device.get('mac_address')})"
                            ):
                                raise _EventNotSaved
                            self.mark_offline(device['device_id'])
                    except _EventNotSaved:
                        continue
                    devices_now_offline.append(device)
                    scan_results['devices_offline'] += 1

            # Also check for devices that just came online (were offline but in online_macs)
            all_offline = [] if skip_transitions else self.list_offline_devices()
            for device in all_offline:
                if device['mac_address'] in online_macs:
                    # Device was offline but is now online
                    try:
                        with self.db.transaction():
                            self.mark_online(device['device_id'])
                            if not self._record_device_event(
                                device['device_id'],
                                'connected',
                                f"Device came online (was {device.get('friendly_name') or device.get('mac_address')})"
                            ):
                                raise _EventNotSaved
                    except _EventNotSaved:
                        continue

            # Update last scan timestamp
            self.config_repo.update_last_scan(datetime.utcnow())

            end_time = datetime.utcnow()
            scan_results['scan_time_seconds'] = (end_time - start_time).total_seconds()

            logger.info(f"Scan update completed: {scan_results}")

        except Exception as e:
            logger.error(f"Error in scan_and_update: {e}")
            scan_results['error'] = str(e)

        return scan_results

    def get_polling_config(self) -> dict:
        """Get polling configuration"""
        return self.config_repo.get_config()

    def set_polling_interval(self, interval_seconds: int) -> dict:
        """Set polling interval"""
        return self.config_repo.set_interval(interval_seconds)

    def update_device_vendor(self, device_id: str, vendor_name: str) -> Optional[dict]:
        """Update device vendor name"""
        return self.device_repo.update_device_metadata(device_id, vendor_name=vendor_name)

    def update_device_friendly_name(self, device_id: str, friendly_name: str) -> Optional[dict]:
        """Update device friendly name"""
        return self.device_repo.update_device_metadata(device_id, friendly_name=friendly_name)

    def update_device_type(self, device_id: str, device_type: str) -> Optional[dict]:
        """Update device type"""
        return self.device_repo.update_device_metadata(device_id, device_type=device_type)

    def set_device_notes(self, device_id: str, notes: str) -> Optional[dict]:
        """Set device notes"""
        return self.device_repo.update_device_metadata(device_id, notes=notes)

    def lookup_vendor_by_mac(self, mac_address: str) -> str:
        """Lookup vendor name by MAC address"""
        return self.oui_service.lookup_vendor(mac_address)

    def create_device_with_vendor(self, mac_address: str, ip_address: Optional[str] = None) -> dict:
        """Create device and auto-populate vendor from MAC address"""
        device = self.create_or_update_device(mac_address, ip_address)
        vendor_name = self.oui_service.lookup_vendor(mac_address)
        if vendor_name != "Unknown Vendor":
            device = self.device_repo.update_device_metadata(device['device_id'], vendor_name=vendor_name)
        return device
