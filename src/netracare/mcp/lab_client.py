"""The clinic's MCP client for the partner lab (`LabPort` over MCP).

Over HTTP it presents `LAB_MCP_TOKEN` (least privilege: orders and pickups, never results).
Each call opens its own short connection from sync code (lab calls are rare: a status check,
a pickup, a sync run). Failures map to `LabUnavailable` (transport, auth, crash) or
`LabRejected(code)` (the lab refused something the patient can fix, e.g. a window gone).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import anyio
from mcp.client.client import Client

from netracare.config import Settings
from netracare.labs.service import LabRejected, LabUnavailable
from netracare.log import get_logger
from netracare.mcp.auth import error_code
from netracare.observability.tracing import traced

log = get_logger(__name__)

Connect = Callable[[], Any]  # returns what `Client(...)` accepts: a server or a transport
_UNAVAILABLE = {"not_authenticated", "forbidden_scope", "internal", "rate_limited"}


def _inputs(_self: object, tool: str, *_a: object, **_k: object) -> dict[str, object]:
    return {"server": "lab", "tool": tool}


def _outputs(out: dict[str, Any]) -> dict[str, object]:
    return {"ok": True, "keys": sorted(out)}


class McpLabClient:
    def __init__(self, connect: Connect, *, timeout_s: float = 10.0) -> None:
        self.connect = connect
        self.timeout_s = timeout_s

    @traced("mcp.client.lab", tags=["mcp", "client", "lab"], inputs=_inputs, outputs=_outputs)
    def call(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        async def go() -> Any:
            with anyio.fail_after(self.timeout_s):
                async with Client(self.connect(), read_timeout_seconds=self.timeout_s) as c:
                    return await c.call_tool(tool, args)

        try:
            res = anyio.run(go)
        except Exception as exc:  # connection refused, timeout, protocol error
            log.warning("labs.mcp_unreachable", tool=tool, error=type(exc).__name__)
            raise LabUnavailable() from None
        if res.is_error:
            text = " ".join(getattr(c, "text", "") for c in res.content or [])
            code = error_code(text)
            log.info("labs.mcp_refused", tool=tool, code=code)
            if code in _UNAVAILABLE:
                raise LabUnavailable(code)
            raise LabRejected(code)
        data: dict[str, Any] = (res.structured_content or {}).get("data") or {}
        return data

    # -- LabPort ------------------------------------------------------------------------------

    def get_order_status(self, order_ref: str) -> dict[str, Any]:
        return self.call("get_order_status", {"order_ref": order_ref})

    def list_pickup_windows(self, order_ref: str) -> list[str]:
        return list(self.call("list_pickup_windows", {"order_ref": order_ref}).get("windows", []))

    def schedule_sample_pickup(self, order_ref: str, window_start: str) -> dict[str, Any]:
        return self.call(
            "schedule_sample_pickup", {"order_ref": order_ref, "window_start": window_start}
        )

    def list_report_events(self, after_id: int) -> list[dict[str, Any]]:
        return list(self.call("list_report_events", {"after_id": after_id}).get("events", []))


def http_connect(url: str, token: str) -> Connect:
    import httpx2
    from mcp.client.streamable_http import streamable_http_client

    def connect() -> Any:
        http = httpx2.AsyncClient(
            headers={"Authorization": f"Bearer {token}"},
            timeout=httpx2.Timeout(10.0, read=30.0),
            follow_redirects=True,
        )
        return streamable_http_client(url, http_client=http)

    return connect


def lab_port_for(settings: Settings) -> McpLabClient | None:
    """The partner lab per `LAB_MODE`: over HTTP (needs `LAB_MCP_TOKEN`), embedded (the mock
    lab in this process, in memory: a one-service demo), or None (labs off)."""
    if settings.lab_mode == "off":
        return None
    if settings.lab_mode == "embedded":
        return embedded_lab()
    token = settings.lab_mcp_token.get_secret_value() if settings.lab_mcp_token else ""
    if not token:
        return None
    return McpLabClient(http_connect(settings.lab_mcp_url, token))


def embedded_lab() -> McpLabClient:
    """The mock partner lab inside this process, seeded with the demo orders. It still runs
    behind the real MCP protocol and the clinic's least-privilege client scopes."""
    from netracare.domain.clock import SystemClock
    from netracare.mcp.lab_server import CLINIC_CLIENT, build_lab_server
    from netracare.mcp.lab_store import lab_engine, lab_sessions, seed_lab

    factory = lab_sessions(lab_engine(":memory:"))
    clock = SystemClock()
    seed_lab(factory, clock.now_utc())
    server = build_lab_server(factory, clock, bound=CLINIC_CLIENT)
    return McpLabClient(lambda: server)
