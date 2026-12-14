"""The clinic MCP server over stdio (Claude Code / Desktop), acting as the token's user."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import anyio
import pytest
from mcp import StdioServerParameters
from mcp.client.client import Client
from sqlalchemy import Engine, select

from netracare.db.models import User
from netracare.db.session import make_session_factory
from netracare.domain.clock import SystemClock
from netracare.domain.enums import Role
from netracare.mcp.__main__ import stdio_principal
from netracare.security.tokens import create_access_token
from tests.fixtures_api import make_settings, patient_email

ROOT = Path(__file__).resolve().parents[3]


def _token(engine: Engine, db_url: str, email: str) -> str:
    with make_session_factory(engine)() as s:
        u = s.scalar(select(User).where(User.email == email))
        assert u is not None
        return create_access_token(u.id, u.role, make_settings(db_url), SystemClock().now_utc())


def test_stdio_needs_a_valid_token(api_engine: Engine, api_db_url: str) -> None:
    settings = make_settings(api_db_url)
    with pytest.raises(ValueError, match="NETRACARE_MCP_TOKEN"):
        stdio_principal(settings, None)
    with pytest.raises(ValueError, match="invalid or expired"):
        stdio_principal(settings, "nope")
    p = stdio_principal(settings, _token(api_engine, api_db_url, patient_email("P010")))
    assert p.user.role is Role.PATIENT and "booking:write" in p.scopes


def test_stdio_round_trip(api_engine: Engine, api_db_url: str) -> None:
    """A real subprocess speaking MCP over stdin/stdout (logs must go to stderr)."""
    settings = make_settings(api_db_url)
    env = {
        **os.environ,
        "DATABASE_URL": api_db_url,
        "JWT_SECRET": settings.jwt_secret.get_secret_value(),
        "ENVIRONMENT": "dev",
        "OPIK_ENABLED": "false",
        "LLM_ENABLED": "false",
        "NETRACARE_MCP_TOKEN": _token(api_engine, api_db_url, patient_email("P010")),
    }
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "netracare.mcp", "serve", "clinic"],
        env=env,
        cwd=str(ROOT),
    )

    async def go() -> tuple[set[str], int]:
        async with Client(params, read_timeout_seconds=60) as c:
            names = {t.name for t in (await c.list_tools()).tools}
            r = await c.call_tool("search_doctors", {})
            return names, len((r.structured_content or {})["data"]["doctors"])

    names, n = anyio.run(go)
    assert "preview_booking" in names and "list_pending_approvals" not in names
    assert n == 5
