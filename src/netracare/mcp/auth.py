"""Who is calling an MCP tool, what they may call, and the guard every tool goes through.

* Over **HTTP** the bearer is the user's normal access JWT. `JwtTokenVerifier` checks it (the
  signature, expiry and an active user in the DB) and attaches the role's scopes; tools read
  it back with `get_access_token()`.
* **In memory** (the agent's gateway) and over **stdio** there is no bearer: the server is
  built for one principal (`bound`), verified the same way before it is built.

Every tool call goes through `McpGuard.check`: a per-user rate limit, then the tool's scope.
Denials are audited. Errors carry a stable code as the first word of the message
(`forbidden_scope: ...`), so clients and evals can match on it.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import anyio
from mcp.server.auth.provider import AccessToken
from mcp.server.mcpserver.exceptions import ToolError
from sqlalchemy.orm import Session

from netracare.config import Settings
from netracare.domain.actor import CurrentUser
from netracare.domain.clock import Clock
from netracare.domain.enums import Role
from netracare.errors import AppError, RateLimitedError
from netracare.log import get_logger
from netracare.mcp.scopes import TOOL_SCOPES, Scope, scopes_for
from netracare.security.actors import load_current_user
from netracare.security.rate_limit import SlidingWindowLimiter
from netracare.security.tokens import decode_access_token
from netracare.services.audit_service import AuditService

log = get_logger(__name__)

SessionFactory = Callable[[], Session]


class McpDenied(ToolError):  # noqa: N818 - an MCP "tool error", not a programming error
    """A refused or failed tool call the client should see. `str()` is `"<code>: <message>"`.
    A `ToolError` reaches the client as `is_error=True` with this text; any other exception is
    masked by the SDK as a crash (so internals never leak)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


_SDK_PREFIX = re.compile(r"^Error executing tool [\w.-]+(: )?")


def error_code(text: str) -> str:
    """The stable code of an MCP tool error: the SDK reports a `ToolError` as
    `"Error executing tool <name>: <our message>"` and ours starts `"<code>: "`. A crash
    (anything that is not a `ToolError`) has no code of ours: `"internal"`."""
    rest = _SDK_PREFIX.sub("", text.strip(), count=1)
    code, sep, _ = rest.partition(":")
    return code.strip() if sep and code.strip().replace("_", "").isalnum() else "internal"


@dataclass(frozen=True)
class Principal:
    user: CurrentUser
    scopes: frozenset[str]

    def can(self, scope: Scope | str) -> bool:
        return str(scope) in self.scopes

    @classmethod
    def for_user(cls, user: CurrentUser) -> Principal:
        return cls(user, frozenset(str(s) for s in scopes_for(user.role)))


def principal_for_token(
    token: str, session_factory: SessionFactory, settings: Settings, clock: Clock
) -> Principal | None:
    """Verify an access JWT and load its (active) user. None if anything is wrong."""
    try:
        claims = decode_access_token(token, settings, clock.now_utc())
    except AppError:
        return None
    with session_factory() as s:
        user = load_current_user(s, claims.user_id)
    return Principal.for_user(user) if user is not None else None


class JwtTokenVerifier:
    """`mcp` TokenVerifier over the API's own access tokens."""

    def __init__(self, session_factory: SessionFactory, settings: Settings, clock: Clock) -> None:
        self.session_factory = session_factory
        self.settings = settings
        self.clock = clock

    async def verify_token(self, token: str) -> AccessToken | None:
        principal = await anyio.to_thread.run_sync(
            principal_for_token, token, self.session_factory, self.settings, self.clock
        )
        if principal is None:
            log.info("mcp.token_rejected")
            return None
        u = principal.user
        return AccessToken(
            token=token,
            client_id=u.id,
            subject=u.id,
            scopes=sorted(principal.scopes),
            claims={
                "role": u.role.value,
                "email": u.email,
                "display_name": u.display_name,
                "doctor_id": u.doctor_id,
            },
        )


def principal_from_access_token(tok: AccessToken) -> Principal:
    claims: dict[str, Any] = tok.claims or {}
    user = CurrentUser(
        id=str(tok.subject or tok.client_id),
        role=Role(str(claims["role"])),
        email=str(claims.get("email", "")),
        display_name=str(claims.get("display_name", "")),
        doctor_id=claims.get("doctor_id"),
    )
    return Principal(user, frozenset(tok.scopes))


def current_principal(bound: Principal | None) -> Principal:
    """The bound principal (in-memory / stdio), else the HTTP bearer's."""
    if bound is not None:
        return bound
    from mcp.server.auth.middleware.auth_context import get_access_token

    tok = get_access_token()
    if tok is None:
        raise McpDenied("not_authenticated", "sign in required")
    return principal_from_access_token(tok)


class McpGuard:
    """Rate limit + scope check + audit for every tool call (shared by all server instances
    of one app, so the rate limit is per user, not per connection)."""

    def __init__(self, session_factory: SessionFactory, settings: Settings, clock: Clock) -> None:
        self.session_factory = session_factory
        self.clock = clock
        self.limiter = SlidingWindowLimiter(settings.mcp_rate_per_min, timedelta(minutes=1))

    def check(
        self,
        principal: Principal,
        tool: str,
        scope: Scope | None = None,
        *,
        audit_session: Session | None = None,
    ) -> None:
        try:
            self.limiter.hit(f"mcp:{principal.user.id}", self.clock.now_utc())
        except RateLimitedError:
            self.audit(
                principal, f"mcp.{tool}.denied", reason="rate_limited", session=audit_session
            )
            raise McpDenied("rate_limited", "too many requests; please wait a moment") from None
        needed = scope or TOOL_SCOPES[tool]
        if not principal.can(needed):
            self.audit(
                principal, f"mcp.{tool}.denied", reason="forbidden_scope", session=audit_session
            )
            raise McpDenied("forbidden_scope", f"your role cannot use {tool}")

    def audit(
        self,
        principal: Principal,
        action: str,
        *,
        entity_type: str = "mcp_tool",
        entity_id: str | None = None,
        after: dict[str, Any] | None = None,
        reason: str | None = None,
        session: Session | None = None,
    ) -> None:
        """Into `session` when given (the caller commits: the agent's in-process path, where a
        second SQLite writer would wait on the request's write lock); otherwise in its own
        transaction, so a denial is recorded even when the call itself writes nothing."""
        if session is not None:
            AuditService(session).record(
                principal.user, action, entity_type, entity_id, after=after, reason=reason
            )
            return
        with self.session_factory() as s:
            AuditService(s).record(
                principal.user, action, entity_type, entity_id, after=after, reason=reason
            )
            s.commit()
