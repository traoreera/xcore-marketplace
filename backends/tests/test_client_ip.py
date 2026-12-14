"""Résolution de l'IP client : X-Forwarded-For seulement via un proxy de confiance."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from middleware.client_ip import client_ip
from middleware.rate_limit import RateLimitMiddleware


def test_direct_client_ignores_forwarded_header():
    assert client_ip("203.0.113.5", "1.2.3.4") == "203.0.113.5"


def test_trusted_proxy_uses_rightmost_untrusted_hop():
    # Le client a forgé "6.6.6.6", le proxy a ajouté sa vraie IP à droite.
    assert client_ip("10.0.0.2", "6.6.6.6, 198.51.100.7") == "198.51.100.7"


def test_chain_of_trusted_proxies():
    assert client_ip("127.0.0.1", "198.51.100.7, 10.0.0.3") == "198.51.100.7"


def test_rotating_forwarded_header_does_not_bypass_rate_limit():
    app = FastAPI()

    @app.get("/x")
    async def x():
        return {}

    app.add_middleware(RateLimitMiddleware, calls=3, period_seconds=60)
    client = TestClient(app)  # pair "testclient", non fiable
    codes = [
        client.get("/x", headers={"X-Forwarded-For": f"9.9.9.{i}"}).status_code
        for i in range(5)
    ]
    assert codes == [200, 200, 200, 429, 429]


def test_trust_any_peer_reads_only_the_proxy_added_hop(monkeypatch):
    monkeypatch.setenv("TRUSTED_PROXIES", "*")
    # Le client a forgé "6.6.6.6" ; le proxy (Vercel) a ajouté l'IP réelle à droite.
    assert client_ip("76.76.21.1", "6.6.6.6, 198.51.100.7") == "198.51.100.7"
    assert client_ip("76.76.21.1", None) == "76.76.21.1"
