"""How the booking agent reaches its tools (Phase 6, Q2).

* `DirectGateway`: the Phase 4 path, calling `agents/booking/tools.py` in process.
* `McpGateway` (default, `AGENT_TOOL_GATEWAY=mcp`): the same tools through the **clinic MCP
  server**, over the in-memory transport: the real protocol, schemas, scope checks and audit,
  with no network hop. One connection per agent turn (about 10 ms to open, about 2 ms per call).

Both return the booking tools' `ToolResult` and record the same tool names, so the agent and
its evals can't tell them apart (`booking_agent_offline` runs on both and must score the same).
Writes go **preview → confirm**, like any MCP client; the agent's code-decided "yes" happens
before, and `client_ref` (derived from the thread and proposal) keeps retries idempotent.

If the MCP transport itself fails, reads fall back to the direct path (logged as
`mcp.fallback`); writes never do: they report `tool_unavailable` and the agent says so.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from contextlib import AbstractContextManager, ExitStack
from dataclasses import replace
from types import TracebackType
from typing import Any, Protocol

from anyio.from_thread import start_blocking_portal
from mcp.client.client import Client
from sqlalchemy.orm import Session

from netracare.agents.booking import tools as bt
from netracare.domain.actor import CurrentUser
from netracare.log import get_logger
from netracare.mcp.auth import Principal, error_code
from netracare.mcp.clinic_server import ClinicDeps, ClinicServer
from netracare.observability.tracing import traced

log = get_logger(__name__)


class ToolGateway(Protocol):
    def search_doctors(self, **raw: Any) -> bt.ToolResult: ...
    def get_availability(self, **raw: Any) -> bt.ToolResult: ...
    def get_my_appointments(self, **raw: Any) -> bt.ToolResult: ...
    def book_appointment(self, **raw: Any) -> bt.ToolResult: ...
    def reschedule_appointment(self, **raw: Any) -> bt.ToolResult: ...
    def cancel_appointment(self, **raw: Any) -> bt.ToolResult: ...


class DirectGateway:
    """The booking tools called in process (no MCP)."""

    def __init__(self, ctx: bt.ToolContext) -> None:
        self.ctx = ctx

    def __enter__(self) -> DirectGateway:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def search_doctors(self, **raw: Any) -> bt.ToolResult:
        return bt.search_doctors(self.ctx, **raw)

    def get_availability(self, **raw: Any) -> bt.ToolResult:
        return bt.get_availability(self.ctx, **raw)

    def get_my_appointments(self, **raw: Any) -> bt.ToolResult:
        return bt.get_my_appointments(self.ctx, **raw)

    def book_appointment(self, **raw: Any) -> bt.ToolResult:
        return bt.book_appointment(self.ctx, **raw)

    def reschedule_appointment(self, **raw: Any) -> bt.ToolResult:
        return bt.reschedule_appointment(self.ctx, **raw)

    def cancel_appointment(self, **raw: Any) -> bt.ToolResult:
        return bt.cancel_appointment(self.ctx, **raw)


class McpTransportError(Exception):
    """The MCP connection itself failed (not a tool's own error)."""


def _client_ref(thread_id: str, proposal_id: str) -> str:
    return hashlib.sha256(f"{thread_id}:{proposal_id}".encode()).hexdigest()[:32]


def _jsonable(raw: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in raw.items():
        if v is None:
            continue
        out[k] = v.isoformat() if hasattr(v, "isoformat") else getattr(v, "value", v)
    return out


def _inputs(_self: object, tool: str, *_a: object, **_k: object) -> dict[str, object]:
    return {"server": "clinic", "tool": tool}


def _outputs(r: bt.ToolResult) -> dict[str, object]:
    return {"ok": r.ok, "error": r.error}


class McpGateway:
    """The booking tools through the clinic MCP server, bound to the agent's caller and using
    the agent's own DB session (so writes stay in the request's transaction, as before)."""

    def __init__(
        self,
        deps: ClinicDeps,
        actor: CurrentUser,
        session: Session,
        *,
        thread_id: str,
        calls: list[str],
        fallback: DirectGateway,
    ) -> None:
        self.deps = deps
        self.actor = actor
        self.session = session
        self.thread_id = thread_id
        self.calls = calls
        self.fallback = fallback
        self._stack: ExitStack | None = None
        self._client: Any = None
        self._portal: Any = None

    # -- connection (one per agent turn) ------------------------------------------------------

    def __enter__(self) -> McpGateway:
        stack = ExitStack()
        try:
            self._portal = stack.enter_context(start_blocking_portal())
            server = ClinicServer(
                self.deps, bound=Principal.for_user(self.actor), session=self.session
            ).mcp
            self._client = stack.enter_context(
                self._portal.wrap_async_context_manager(Client(server))
            )
        except BaseException:
            stack.close()
            raise
        self._stack = stack
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        stack, self._stack, self._client = self._stack, None, None
        if stack is not None:
            stack.__exit__(exc_type, exc, tb)

    @traced("mcp.client.clinic", tags=["mcp", "client"], inputs=_inputs, outputs=_outputs)
    def call(self, tool: str, args: dict[str, Any]) -> bt.ToolResult:
        if self._client is None:
            raise McpTransportError("no MCP session (use the gateway as a context manager)")
        try:
            res = self._portal.call(self._client.call_tool, tool, _jsonable(args))
        except Exception as exc:
            raise McpTransportError(type(exc).__name__) from exc
        if res.is_error:
            text = " ".join(getattr(c, "text", "") for c in res.content or [])
            code = "invalid_arguments" if "validation error" in text else error_code(text)
            return bt.ToolResult(False, error=code, message=text[-200:])
        out: dict[str, Any] = res.structured_content or {}
        return bt.ToolResult(
            bool(out.get("ok")),
            dict(out.get("data") or {}),
            out.get("error"),
            str(out.get("message") or ""),
            dict(out.get("details") or {}),
        )

    def _read(
        self, name: str, tool: str, args: dict[str, Any], direct: Callable[[], bt.ToolResult]
    ) -> bt.ToolResult:
        self.calls.append(name)
        try:
            return self.call(tool, args)
        except McpTransportError as exc:
            log.warning("mcp.fallback", tool=tool, error=str(exc))
            return direct()

    def _write(self, name: str, preview: str, args: dict[str, Any]) -> bt.ToolResult:
        self.calls.append(name)
        try:
            prev = self.call(preview, args)
            if not prev.ok:
                return prev
            return self.call("confirm", {"confirmation_token": prev.data["confirmation_token"]})
        except McpTransportError as exc:
            log.warning("mcp.write_unavailable", tool=preview, error=str(exc))
            return bt.ToolResult(
                False, error="tool_unavailable", message="the booking system is not reachable"
            )

    # -- ToolGateway --------------------------------------------------------------------------

    def search_doctors(self, **raw: Any) -> bt.ToolResult:
        return self._read(
            "search_doctors", "search_doctors", raw, lambda: self.fallback.search_doctors(**raw)
        )

    def get_availability(self, **raw: Any) -> bt.ToolResult:
        return self._read(
            "get_availability",
            "get_availability",
            raw,
            lambda: self.fallback.get_availability(**raw),
        )

    def get_my_appointments(self, **raw: Any) -> bt.ToolResult:
        return self._read(
            "get_my_appointments",
            "list_my_appointments",
            raw,
            lambda: self.fallback.get_my_appointments(**raw),
        )

    def book_appointment(self, **raw: Any) -> bt.ToolResult:
        args = {k: v for k, v in raw.items() if k != "proposal_id"}
        args["client_ref"] = _client_ref(self.thread_id, str(raw.get("proposal_id")))
        return self._write("book_appointment", "preview_booking", args)

    def reschedule_appointment(self, **raw: Any) -> bt.ToolResult:
        args = {k: v for k, v in raw.items() if k != "proposal_id"}
        args["client_ref"] = _client_ref(self.thread_id, str(raw.get("proposal_id")))
        return self._write("reschedule_appointment", "preview_reschedule", args)

    def cancel_appointment(self, **raw: Any) -> bt.ToolResult:
        return self._write("cancel_appointment", "preview_cancel", raw)


GatewayFactory = Callable[[Any], AbstractContextManager[Any]]


def mcp_gateway_factory(deps: ClinicDeps) -> GatewayFactory:
    """`BookingAgent.gateway_factory` for the MCP path: built per turn from the runtime."""

    def make(rt: Any) -> McpGateway:
        ctx = bt.ToolContext(rt.session, rt.clock, rt.settings, rt.actor, rt.thread_id, rt.llm)
        turn_deps = replace(
            deps, clock=rt.clock, settings=rt.settings, llm_factory=lambda: rt.llm
        )  # the runtime's own clock/settings/LLM, exactly as the direct tools see them
        return McpGateway(
            turn_deps,
            rt.actor,
            rt.session,
            thread_id=rt.thread_id,
            calls=rt.tool_calls,
            fallback=DirectGateway(ctx),  # its own call list: names are recorded once, here
        )

    return make
