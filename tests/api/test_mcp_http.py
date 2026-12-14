"""The clinic MCP server over streamable HTTP at /mcp, mounted in the API."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.fixtures_api import FRONTDESK, Headers, patient_email

H = {"accept": "application/json, text/event-stream", "content-type": "application/json"}
INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"},
    },
}


def _rpc(client: TestClient, auth: Headers | None, method: str, params: dict[str, Any]) -> Any:
    headers = {**H, **(dict(auth.items()) if auth else {})}
    init = client.post("/mcp", headers=headers, json=INIT)
    assert init.status_code == 200, init.text
    pv = init.json()["result"]["protocolVersion"]
    r = client.post(
        "/mcp",
        headers={**headers, "mcp-protocol-version": pv},
        json={"jsonrpc": "2.0", "id": 2, "method": method, "params": params},
    )
    assert r.status_code == 200, r.text
    return r.json()["result"]


def test_no_or_bad_token_is_401(client: TestClient) -> None:
    r = client.post("/mcp", headers=H, json=INIT)
    assert r.status_code == 401 and "Bearer" in r.headers["www-authenticate"]
    r = client.post("/mcp", headers={**H, "authorization": "Bearer nope"}, json=INIT)
    assert r.status_code == 401


def test_wrong_host_is_refused(client: TestClient, patient_headers: Headers) -> None:
    r = client.post(
        "/mcp", headers={**H, **dict(patient_headers.items()), "host": "evil.example"}, json=INIT
    )
    assert r.status_code == 421  # DNS-rebinding protection


def test_tools_are_scoped_to_the_bearer(client: TestClient, login: Callable[..., Headers]) -> None:
    patient = login(patient_email("P010"))
    desk = login(FRONTDESK)
    p_tools = {t["name"] for t in _rpc(client, patient, "tools/list", {})["tools"]}
    d_tools = {t["name"] for t in _rpc(client, desk, "tools/list", {})["tools"]}
    assert "preview_booking" in p_tools and "list_pending_approvals" not in p_tools
    assert "list_pending_approvals" in d_tools
    res = _rpc(client, patient, "tools/call", {"name": "list_pending_approvals", "arguments": {}})
    assert res["isError"] and "forbidden_scope" in json.dumps(res["content"])
    res = _rpc(client, patient, "tools/call", {"name": "search_doctors", "arguments": {}})
    assert not res["isError"] and len(res["structuredContent"]["data"]["doctors"]) == 5


def test_rest_routes_still_win(client: TestClient) -> None:
    assert client.get("/health").json()["status"] == "ok"


def test_mcp_survives_a_second_lifespan(app: FastAPI) -> None:
    """The SDK's session manager runs once; each app lifespan gets a fresh one."""
    for _ in range(2):
        with TestClient(app) as c:
            r = c.post("/mcp", headers=H, json=INIT)
            assert r.status_code == 401  # answered by the MCP app (auth), not a crash
