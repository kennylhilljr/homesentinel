"""Fail fast when a device or cloud service cannot be reached.

One circuit breaker per host, shared by every client that talks to it. After
FAILURE_THRESHOLD connection failures in a row, calls fail immediately for
COOL_DOWN_SECONDS. Then a single call is let through to probe the host: success
ends the cool-down, failure starts another one.
"""

import logging
import math
import threading
import time
from typing import Any, Dict
from urllib.parse import urlsplit

import requests
from requests.adapters import HTTPAdapter

logger = logging.getLogger(__name__)

CONNECT_TIMEOUT = 3.0
SSH_CONNECT_TIMEOUT = 5.0
FAILURE_THRESHOLD = 2
COOL_DOWN_SECONDS = 60.0

clock = time.monotonic


class DeviceUnavailableError(requests.exceptions.ConnectionError):
    """The host is cooling down; nothing was sent."""


class CircuitBreaker:
    def __init__(self, host: str) -> None:
        self.host = host
        self._lock = threading.Lock()
        self._failures = 0
        self._blocked_until = 0.0

    def check(self) -> None:
        """Raise DeviceUnavailableError while cooling down."""
        with self._lock:
            if self._failures < FAILURE_THRESHOLD:
                return
            now = clock()
            if now < self._blocked_until:
                raise DeviceUnavailableError(
                    f"{self.host} is unavailable, next attempt in {math.ceil(self._blocked_until - now)}s"
                )
            # This caller probes the host; the others keep waiting meanwhile.
            self._blocked_until = now + COOL_DOWN_SECONDS

    def record_failure(self) -> None:
        with self._lock:
            self._failures += 1
            if self._failures >= FAILURE_THRESHOLD:
                self._blocked_until = clock() + COOL_DOWN_SECONDS
                logger.warning(
                    "%s unreachable, pausing for %.0fs", self.host, COOL_DOWN_SECONDS
                )

    def record_success(self) -> None:
        with self._lock:
            self._failures = 0

    def retry_after(self) -> int:
        """Seconds left in the cool-down, 0 if calls are allowed."""
        with self._lock:
            if self._failures < FAILURE_THRESHOLD:
                return 0
            return max(0, math.ceil(self._blocked_until - clock()))


_breakers: Dict[str, CircuitBreaker] = {}
_registry_lock = threading.Lock()


def breaker_for(url: str) -> CircuitBreaker:
    parts = urlsplit(url)
    port = parts.port or {"https": 443, "ssh": 22}.get(parts.scheme, 80)
    host = f"{parts.hostname}:{port}"
    with _registry_lock:
        return _breakers.setdefault(host, CircuitBreaker(host))


def status(*urls: str) -> Dict[str, Any]:
    """Fields an API response uses to say whether an integration is reachable.

    An integration that uses several addresses is unavailable while any of them is.
    """
    seconds = max(breaker_for(url).retry_after() for url in urls)
    return {"available": seconds == 0, "retry_after_seconds": seconds}


def reset() -> None:
    """Forget every failure, for example after the user changes a connection setting."""
    with _registry_lock:
        _breakers.clear()


class FailFastAdapter(HTTPAdapter):
    """requests adapter with a short connect timeout and the per-host cool-down."""

    def send(self, request, **kwargs):
        breaker = breaker_for(request.url)
        breaker.check()
        timeout = kwargs.get("timeout")
        if not isinstance(timeout, tuple):
            connect = (
                CONNECT_TIMEOUT if timeout is None else min(CONNECT_TIMEOUT, timeout)
            )
            kwargs["timeout"] = (connect, timeout)
        try:
            response = super().send(request, **kwargs)
        except requests.exceptions.ReadTimeout:
            breaker.record_success()  # slow, but it accepted the connection
            raise
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout):
            breaker.record_failure()
            raise
        breaker.record_success()
        return response


def fail_fast_session(max_retries: Any = 0) -> requests.Session:
    session = requests.Session()
    adapter = FailFastAdapter(max_retries=max_retries)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session
