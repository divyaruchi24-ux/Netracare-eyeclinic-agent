"""Connect a skill script to the NetraCare clinic MCP server (same file in every skill).

* `NETRACARE_MCP_URL` set (e.g. http://localhost:8001/mcp): streamable HTTP, bearer token.
* otherwise: stdio, starting `python -m netracare.mcp serve clinic` (run from the repo).

Either way the token is `NETRACARE_MCP_TOKEN`: the clinic acts as that user, with that role's
tools only. Mint one for a demo user with `python -m netracare.mcp token --email ...`.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Awaitable, Callable
from typing import Any

import anyio

Run = Callable[[Any, dict[str, Any]], Awaitable[dict[str, Any]]]


def _transport() -> Any:
    token = os.environ.get("NETRACARE_MCP_TOKEN", "")
    if not token:
        raise SystemExit("set NETRACARE_MCP_TOKEN (python -m netracare.mcp token --email ...)")
    url = os.environ.get("NETRACARE_MCP_URL", "")
    if url:
        import httpx2
        from mcp.client.streamable_http import streamable_http_client

        http = httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=30.0)
        return streamable_http_client(url, http_client=http)
    from mcp import StdioServerParameters

    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "netracare.mcp", "serve", "clinic"],
        env={**os.environ, "NETRACARE_MCP_TOKEN": token},
    )


async def call(client: Any, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    """Call a clinic tool; returns its `ToolOut` ({ok, data, error, message}) or an error."""
    res = await client.call_tool(tool, args)
    if res.is_error:
        text = " ".join(getattr(c, "text", "") for c in res.content or [])
        return {"ok": False, "error": "tool_error", "message": text}
    out: dict[str, Any] = res.structured_content or {}
    return out


def main(run: Run, args: dict[str, Any]) -> None:
    from mcp.client.client import Client

    async def go() -> dict[str, Any]:
        async with Client(_transport()) as client:
            return await run(client, args)

    print(json.dumps(anyio.run(go), indent=2, ensure_ascii=False))
