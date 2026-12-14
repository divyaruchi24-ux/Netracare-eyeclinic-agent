"""MCP test helpers: the clinic server bound to a seeded user, called over the in-memory
transport (the real protocol, no network)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import anyio
import pytest
from mcp.client.client import Client
from mcp.server.mcpserver import MCPServer
from mcp.shared.exceptions import MCPError
from sqlalchemy import Engine, select

from netracare.db.models import User
from netracare.db.session import make_session_factory
from netracare.mcp.auth import McpGuard, Principal, error_code
from netracare.mcp.clinic_server import ClinicDeps, build_clinic_server
from netracare.rag.embeddings import HashingEmbedder
from netracare.rag.retriever import RetrievalIndex
from netracare.security.actors import load_current_user
from tests.fixtures_api import make_settings
from tests.fixtures_rag import hashing_store_from_db
from tests.helpers import MutableClock


@pytest.fixture
def clinic_deps(api_engine: Engine, api_db_url: str, clock: MutableClock) -> ClinicDeps:
    factory = make_session_factory(api_engine)
    settings = make_settings(api_db_url)
    index = RetrievalIndex(
        factory, HashingEmbedder(), hashing_store_from_db(factory), None, settings
    )
    return ClinicDeps(
        session_factory=factory,
        settings=settings,
        clock=clock,
        guard=McpGuard(factory, settings, clock),
        retrieval=lambda: index,
    )


def principal_for(engine: Engine, email: str) -> Principal:
    with make_session_factory(engine)() as s:
        uid = s.scalar(select(User.id).where(User.email == email))
        assert uid is not None, email
        user = load_current_user(s, uid)
    assert user is not None
    return Principal.for_user(user)


@pytest.fixture
def server_for(clinic_deps: ClinicDeps, api_engine: Engine) -> Callable[[str], MCPServer]:
    def make(email: str) -> MCPServer:
        return build_clinic_server(clinic_deps, bound=principal_for(api_engine, email))

    return make


class Called:
    """A tool result: `.ok`/`.data`/`.error` for `ToolOut`, `.denied` for an MCP tool error."""

    def __init__(self, raw: Any) -> None:
        self.raw = raw
        self.is_error = bool(raw.is_error)
        self.text = " ".join(getattr(c, "text", "") for c in raw.content or [])
        out = raw.structured_content or {}
        self.ok = bool(out.get("ok")) and not self.is_error
        self.data: dict[str, Any] = out.get("data") or {}
        self.error: str | None = out.get("error")

    @property
    def denied(self) -> str | None:
        """The stable code of an MCP tool error (`"forbidden_scope"`), else None."""
        if not self.is_error:
            return None
        return error_code(self.text)


def call(server: MCPServer, tool: str, args: dict[str, Any] | None = None) -> Called:
    async def go() -> Any:
        async with Client(server) as c:
            return await c.call_tool(tool, args or {})

    return Called(anyio.run(go))


def tool_names(server: MCPServer) -> set[str]:
    async def go() -> set[str]:
        async with Client(server) as c:
            return {t.name for t in (await c.list_tools()).tools}

    return anyio.run(go)


def read(server: MCPServer, uri: str) -> str:
    async def go() -> str:
        async with Client(server) as c:
            try:
                res = await c.read_resource(uri)
            except MCPError as exc:  # a protocol error (e.g. resource not found)
                return f"error: {exc}"
            return " ".join(getattr(x, "text", "") for x in res.contents)

    return anyio.run(go)
