"""Restrict Data HTTP and WebSocket access to configured ASGI peers."""

from __future__ import annotations

import ipaddress
import os

from starlette.responses import JSONResponse


DEFAULT_NETWORKS = "127.0.0.0/8,::1/128,100.64.0.0/10,fd7a:115c:a1e0::/48"
ENV_NAME = "RTB_DATA_ALLOWED_NETWORKS"


def load_allowed_networks():
    """Parse the process configuration, rejecting malformed or empty entries."""
    value = os.environ.get(ENV_NAME, DEFAULT_NETWORKS)
    try:
        parts = [part.strip() for part in value.split(",")]
        if any(not part or "/" not in part for part in parts):
            raise ValueError("expected comma-separated CIDRs")
        return tuple(ipaddress.ip_network(part, strict=True) for part in parts)
    except ValueError as exc:
        raise ValueError(f"Invalid {ENV_NAME}: {exc}") from exc


class DataNetworkAllowlistMiddleware:
    """Use only the client IP in the ASGI scope, never forwarding headers."""

    def __init__(self, app, networks=None):
        self.app = app
        self.networks = load_allowed_networks() if networks is None else networks

    def _allowed(self, client):
        if not isinstance(client, (tuple, list)) or not client:
            return False
        try:
            address = ipaddress.ip_address(client[0])
        except (ValueError, TypeError):
            return False
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            address = address.ipv4_mapped
        return any(address.version == network.version and address in network for network in self.networks)

    async def __call__(self, scope, receive, send):
        kind = scope["type"]
        if kind not in ("http", "websocket") or self._allowed(scope.get("client")):
            await self.app(scope, receive, send)
        elif kind == "http":
            response = JSONResponse({"detail": "forbidden"}, status_code=403,
                                    headers={"Cache-Control": "no-store"})
            await response(scope, receive, send)
        else:
            await send({"type": "websocket.close", "code": 1008})
