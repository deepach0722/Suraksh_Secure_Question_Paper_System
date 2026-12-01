"""Trusted proxy metadata adapter for client IP and optional opaque location.

Forwarded headers are ignored unless the direct socket peer is in the explicit
trusted-proxy CIDR list. The edge proxy must overwrite X-Forwarded-For and strip
any client-provided X-Suraksh-Trusted-Location-ID before injecting its value.
"""
import ipaddress


class TrustedRequestMetadataMiddleware:
    def __init__(self, app, trusted_proxy_cidrs: str = ""):
        self.app = app
        self.networks = []
        for value in trusted_proxy_cidrs.split(","):
            value = value.strip()
            if value:
                try:
                    self.networks.append(ipaddress.ip_network(value, strict=False))
                except ValueError as exc:
                    raise RuntimeError("TRUSTED_PROXY_CIDRS contains an invalid network.") from exc

    def _trusted(self, address):
        return any(address.version == network.version and address in network for network in self.networks)

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http" and self.networks:
            peer = scope.get("client")
            try:
                peer_ip = ipaddress.ip_address(peer[0]) if peer else None
            except ValueError:
                peer_ip = None
            if peer_ip and self._trusted(peer_ip):
                headers = {}
                for name, value in scope.get("headers", []):
                    headers.setdefault(name.lower(), []).append(value)
                forwarded_values = headers.get(b"x-forwarded-for", [])
                if len(forwarded_values) == 1:
                    raw_chain = forwarded_values[0].decode("latin-1").split(",")
                    chain = []
                    try:
                        if not raw_chain or len(raw_chain) > 20:
                            raise ValueError("invalid forwarded chain")
                        chain = [ipaddress.ip_address(value.strip()) for value in raw_chain]
                    except ValueError:
                        chain = []
                    # Ignore trusted proxy hops from the right; the first
                    # untrusted address is the client supplied by the edge.
                    for candidate in reversed(chain):
                        if not self._trusted(candidate):
                            scope["suraksh_client_ip"] = str(candidate)
                            break
                location_values = headers.get(b"x-suraksh-trusted-location-id", [])
                if len(location_values) == 1:
                    location_id = location_values[0].decode("utf-8", errors="ignore").strip()
                    if location_id and len(location_id) <= 256:
                        scope["suraksh_trusted_location"] = {
                            "trusted": True,
                            "source": "trusted_middleware",
                            "location_id": location_id,
                        }
        await self.app(scope, receive, send)
