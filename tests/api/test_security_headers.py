"""Phase 7 hardening: security headers on every response, and a request body size limit."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from netracare.api.middleware import BodySizeLimitMiddleware, SecurityHeadersMiddleware


def test_hardening_headers(client: TestClient) -> None:
    h = client.get("/health").headers
    assert h["x-content-type-options"] == "nosniff"
    assert h["x-frame-options"] == "DENY"
    assert h["referrer-policy"] == "no-referrer"
    assert "default-src 'none'" in h["content-security-policy"]
    assert "strict-transport-security" not in h  # dev: no TLS locally
    docs = client.get("/docs").headers["content-security-policy"]
    assert "cdn.jsdelivr.net" in docs and "frame-ancestors 'none'" in docs
    err = client.get("/no-such-route").headers  # errors carry them too
    assert err["x-content-type-options"] == "nosniff"


def test_hsts_in_production() -> None:
    app = FastAPI()
    app.add_middleware(SecurityHeadersMiddleware, hsts=True)

    @app.get("/x")
    def x() -> dict[str, bool]:
        return {"ok": True}

    with TestClient(app) as c:
        assert "max-age=31536000" in c.get("/x").headers["strict-transport-security"]


def test_body_size_limit() -> None:
    app = FastAPI()
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=100)

    @app.post("/echo")
    async def echo(body: dict[str, str]) -> dict[str, str]:
        return body

    with TestClient(app) as c:
        assert c.post("/echo", json={"a": "b"}).status_code == 200
        big = c.post("/echo", json={"a": "x" * 500})
        assert big.status_code == 413 and big.json()["error"]["code"] == "payload_too_large"

        def chunks():  # no Content-Length: the streaming check still applies
            yield b'{"a": "'
            yield b"x" * 500
            yield b'"}'

        streamed = c.post("/echo", content=chunks(), headers={"content-type": "application/json"})
        assert streamed.status_code == 413
