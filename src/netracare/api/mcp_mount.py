"""Serve the clinic MCP server from the API at `/mcp` (streamable HTTP, Phase 6).

The bearer is the user's normal access JWT (the same login as the UI). The MCP app is mounted
last, so every REST route still matches first; its session manager runs in the API lifespan.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from starlette.routing import Match, Mount
from starlette.types import ASGIApp, Scope

from netracare.mcp.auth import McpGuard
from netracare.mcp.clinic_server import ClinicDeps, build_clinic_http_app


def clinic_deps_for(state: Any) -> ClinicDeps:
    """Clinic MCP dependencies from the API's app state (shared with the agent's gateway)."""
    from netracare.api.deps import llm_client_for, retrieval_index_for

    guard = getattr(state, "mcp_guard", None)
    if guard is None:
        guard = state.mcp_guard = McpGuard(state.session_factory, state.settings, state.clock)
    return ClinicDeps(
        session_factory=state.session_factory,
        settings=state.settings,
        clock=state.clock,
        guard=guard,
        llm_factory=lambda: llm_client_for(state),
        retrieval=lambda: retrieval_index_for(state),
        lab=lambda: getattr(state, "lab_port", None),
    )


MCP_PATHS = ("/mcp", "/.well-known/oauth-protected-resource")


class _PathMount(Mount):
    """A root mount that only claims the MCP paths, so every other request (including routes
    added later and unknown paths) is still handled by the API's own routing and errors."""

    def __init__(self, app: ASGIApp, prefixes: tuple[str, ...]) -> None:
        super().__init__("", app=app)
        self.prefixes = prefixes

    def matches(self, scope: Scope) -> tuple[Match, Scope]:
        if scope["type"] == "http" and str(scope.get("path", "")).startswith(self.prefixes):
            return super().matches(scope)
        return Match.NONE, {}


def install_mcp(app: FastAPI) -> None:
    server, mcp_app = build_clinic_http_app(clinic_deps_for(app.state))
    mount = _PathMount(mcp_app, MCP_PATHS)
    app.state.mcp_server = server
    app.state.mcp_mount = mount
    app.router.routes.append(mount)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Runs the MCP session manager. The SDK allows one run per manager, so each lifespan
    (e.g. several test clients, or a server restart in-process) gets a fresh server and app."""
    if app.state.settings.rag_warmup_on_start:
        import threading

        from netracare.api.deps import retrieval_index_for

        threading.Thread(
            target=retrieval_index_for, args=(app.state,), name="rag-warmup", daemon=True
        ).start()
    scheduler = None
    if app.state.settings.jobs_interval_min > 0:
        from netracare.scheduler import JobScheduler

        scheduler = JobScheduler(app.state, app.state.settings.jobs_interval_min)
        scheduler.start()
    try:
        async with _mcp_session(app):
            yield
    finally:
        if scheduler is not None:
            scheduler.stop()


@asynccontextmanager
async def _mcp_session(app: FastAPI) -> AsyncIterator[None]:
    server = getattr(app.state, "mcp_server", None)
    if server is None:
        yield
        return
    if getattr(app.state, "mcp_started", False):
        server, mcp_app = build_clinic_http_app(clinic_deps_for(app.state))
        app.state.mcp_server = server
        app.state.mcp_mount.app = mcp_app
    app.state.mcp_started = True
    async with server.session_manager.run():
        yield
