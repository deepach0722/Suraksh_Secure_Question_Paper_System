"""Trusted proxy metadata tests; no network or database is used."""
import unittest

from app.services.request_metadata import TrustedRequestMetadataMiddleware


class TrustedRequestMetadataTests(unittest.IsolatedAsyncioTestCase):
    async def _invoke(self, middleware, scope):
        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(_message):
            return None

        await middleware(scope, receive, send)

    async def test_untrusted_peer_cannot_supply_forwarded_ip_or_location(self):
        captured = {}

        async def app(scope, _receive, _send):
            captured.update(scope)

        middleware = TrustedRequestMetadataMiddleware(app, "172.20.0.0/16")
        scope = {"type": "http", "client": ("198.51.100.7", 1234),
                 "headers": [(b"x-forwarded-for", b"203.0.113.10"),
                             (b"x-suraksh-trusted-location-id", b"fake-campus")]}
        await self._invoke(middleware, scope)
        self.assertNotIn("suraksh_client_ip", captured)
        self.assertNotIn("suraksh_trusted_location", captured)

    async def test_trusted_proxy_chain_and_opaque_location_are_accepted(self):
        captured = {}

        async def app(scope, _receive, _send):
            captured.update(scope)

        middleware = TrustedRequestMetadataMiddleware(app, "172.20.0.0/16")
        scope = {"type": "http", "client": ("172.20.0.1", 1234),
                 "headers": [(b"x-forwarded-for", b"203.0.113.10, 172.20.0.2"),
                             (b"x-suraksh-trusted-location-id", b"opaque-location-7")]}
        await self._invoke(middleware, scope)
        self.assertEqual(captured["suraksh_client_ip"], "203.0.113.10")
        self.assertEqual(captured["suraksh_trusted_location"], {
            "trusted": True, "source": "trusted_middleware", "location_id": "opaque-location-7"})

    async def test_invalid_proxy_chain_does_not_set_forwarded_metadata(self):
        captured = {}

        async def app(scope, _receive, _send):
            captured.update(scope)

        middleware = TrustedRequestMetadataMiddleware(app, "172.20.0.0/16")
        scope = {"type": "http", "client": ("172.20.0.1", 1234),
                 "headers": [(b"x-forwarded-for", b"not-an-ip") ]}
        await self._invoke(middleware, scope)
        self.assertNotIn("suraksh_client_ip", captured)


if __name__ == "__main__":
    unittest.main()
