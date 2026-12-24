"""
Refuse requests that another website makes through the owner's browser.

Without an API key, the network address is the only protection. A page on any site can
still reach it from the owner's browser in two ways:

- It points its own name at this address (DNS rebinding). The browser then treats the API
  as part of that site. The Host header still carries the site's name, so it is refused.
- It sends a write without reading the answer. CORS does not stop that. The Origin header
  names the other site, so it is refused.

With an API key set, both attacks fail because the other site does not have the key.
"""

import ipaddress
from urllib.parse import urlsplit

from starlette.datastructures import Headers
from starlette.responses import JSONResponse

from middleware import auth

# Public DNS does not serve these, so no other site can point them here.
_HOME_SUFFIXES = (".local", ".lan", ".home.arpa")
_WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def _netloc(origin: str) -> str:
    """host:port of an origin, or "" if it has none. The scheme may be missing."""
    try:
        return urlsplit(origin if "//" in origin else f"//{origin}").netloc.lower()
    except ValueError:
        return ""


def _hostname(netloc: str) -> str:
    try:
        return (urlsplit(f"//{netloc}").hostname or "").rstrip(".")
    except ValueError:
        return ""


class LocalRequestMiddleware:
    def __init__(self, app, allowed_origins):
        self.app = app
        origins = [origin.strip() for origin in allowed_origins if origin.strip()]
        self.allow_all = "*" in origins
        self.allowed_netlocs = {_netloc(origin) for origin in origins}
        self.allowed_hosts = {_hostname(netloc) for netloc in self.allowed_netlocs}

    async def __call__(self, scope, receive, send):
        if (
            scope["type"] == "http"
            and not auth.HOMESENTINEL_API_KEY
            and not self.allow_all
        ):
            problem = self._problem(scope["method"], Headers(scope=scope))
            if problem:
                response = JSONResponse(status_code=403, content={"detail": problem})
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)

    def _problem(self, method: str, headers: Headers):
        host = headers.get("host", "").lower()
        if host and not self._host_allowed(_hostname(host)):
            return (
                "This host name is not allowed. Add its address to CORS_ORIGINS, "
                "or set HOMESENTINEL_API_KEY."
            )
        origin = headers.get("origin")
        if method in _WRITE_METHODS and origin is not None:
            netloc = _netloc(origin)
            if not netloc or (netloc != host and netloc not in self.allowed_netlocs):
                return "This change came from another website, so it was refused."
        return None

    def _host_allowed(self, name: str) -> bool:
        if not name:
            return False
        if name in self.allowed_hosts or "." not in name:
            return True
        if name.endswith(_HOME_SUFFIXES):
            return True
        try:
            ipaddress.ip_address(name)
        except ValueError:
            return False
        return True
