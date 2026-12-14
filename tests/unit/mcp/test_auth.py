"""MCP auth: JWT verification, role → scopes, the guard (rate limit, scope, audit), demo tokens."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import anyio
import pytest
from pydantic import SecretStr
from sqlalchemy import Engine, select

from netracare.db.models import AuditLog, User
from netracare.db.session import make_session_factory
from netracare.domain.actor import CurrentUser
from netracare.domain.enums import Role
from netracare.mcp.auth import (
    JwtTokenVerifier,
    McpDenied,
    McpGuard,
    Principal,
    current_principal,
    principal_from_access_token,
)
from netracare.mcp.scopes import ROLE_SCOPES, TOOL_SCOPES, Scope, scopes_for, tools_for
from netracare.security.tokens import create_access_token
from tests.fixtures_api import DOCTOR_EMAILS, FRONTDESK, make_settings, patient_email
from tests.helpers import MutableClock


def _user(engine: Engine, email: str) -> User:
    with make_session_factory(engine)() as s:
        u = s.scalar(select(User).where(User.email == email))
        assert u is not None
        return u


def _verify(verifier: JwtTokenVerifier, token: str) -> Any:
    return anyio.run(verifier.verify_token, token)


def test_role_scope_matrix_is_least_privilege() -> None:
    patient = scopes_for(Role.PATIENT)
    assert Scope.BOOKING_WRITE in patient and Scope.APPROVALS_READ not in patient
    assert Scope.VISIT_SUMMARY_DRAFT not in patient
    assert scopes_for(Role.DOCTOR) >= {Scope.VISIT_SUMMARY_DRAFT, Scope.APPOINTMENTS_READ}
    assert Scope.BOOKING_WRITE not in scopes_for(Role.DOCTOR)
    admin = scopes_for(Role.ADMIN)
    assert Scope.BOOKING_WRITE not in admin and Scope.LABS_READ not in admin
    assert set(ROLE_SCOPES) == set(Role)
    assert "draft_visit_summary" not in tools_for(frozenset(patient))
    assert "list_pending_approvals" in tools_for(frozenset(scopes_for(Role.FRONT_DESK)))
    assert set(TOOL_SCOPES.values()) <= set(Scope)  # every tool needs a real scope


def test_verifier_accepts_valid_token_with_role_scopes(
    api_engine: Engine, api_db_url: str, clock: MutableClock
) -> None:
    settings = make_settings(api_db_url)
    u = _user(api_engine, DOCTOR_EMAILS["D5"])
    verifier = JwtTokenVerifier(make_session_factory(api_engine), settings, clock)
    tok = _verify(verifier, create_access_token(u.id, u.role, settings, clock.now_utc()))
    assert tok is not None and tok.subject == u.id
    assert set(tok.scopes) == {str(s) for s in scopes_for(Role.DOCTOR)}
    p = principal_from_access_token(tok)
    assert p.user.role is Role.DOCTOR and p.user.doctor_id and p.can(Scope.VISIT_SUMMARY_DRAFT)
    assert p.user.display_name  # loaded from the DB, not trusted from the token


def test_verifier_rejects_forged_expired_and_inactive(
    api_engine: Engine, api_db_url: str, clock: MutableClock
) -> None:
    settings = make_settings(api_db_url)
    factory = make_session_factory(api_engine)
    verifier = JwtTokenVerifier(factory, settings, clock)
    u = _user(api_engine, patient_email("P010"))
    good = create_access_token(u.id, u.role, settings, clock.now_utc())
    assert _verify(verifier, good[:-3] + "abc") is None  # bad signature
    assert _verify(verifier, "not-a-jwt") is None
    other = settings.model_copy(update={"jwt_secret": SecretStr("x" * 40)})
    assert _verify(verifier, create_access_token(u.id, u.role, other, clock.now_utc())) is None
    clock.advance(timedelta(minutes=settings.access_token_minutes + 1))
    assert _verify(verifier, good) is None  # expired
    fresh = create_access_token(u.id, u.role, settings, clock.now_utc())
    with factory() as s:
        row = s.get(User, u.id)
        assert row is not None
        row.is_active = False
        s.commit()
    assert _verify(verifier, fresh) is None  # deactivated after the token was issued


def test_role_comes_from_db_not_token(
    api_engine: Engine, api_db_url: str, clock: MutableClock
) -> None:
    """A patient token claiming to be admin still gets patient scopes."""
    settings = make_settings(api_db_url)
    u = _user(api_engine, patient_email("P010"))
    verifier = JwtTokenVerifier(make_session_factory(api_engine), settings, clock)
    tok = _verify(verifier, create_access_token(u.id, Role.ADMIN, settings, clock.now_utc()))
    assert tok is not None and principal_from_access_token(tok).user.role is Role.PATIENT


def test_current_principal_needs_a_bound_principal_or_bearer() -> None:
    user = CurrentUser("u1", Role.PATIENT, "p@x.example", "P")
    bound = Principal.for_user(user)
    assert current_principal(bound) is bound
    with pytest.raises(McpDenied) as info:
        current_principal(None)  # no HTTP request in flight
    assert info.value.code == "not_authenticated"


def test_guard_scope_denial_rate_limit_and_audit(
    api_engine: Engine, api_db_url: str, clock: MutableClock
) -> None:
    factory = make_session_factory(api_engine)
    settings = make_settings(api_db_url).model_copy(update={"mcp_rate_per_min": 3})
    guard = McpGuard(factory, settings, clock)
    u = _user(api_engine, patient_email("P010"))
    p = Principal.for_user(CurrentUser(u.id, Role.PATIENT, u.email, "P"))
    guard.check(p, "search_doctors")
    with pytest.raises(McpDenied, match=r"^forbidden_scope: ") as info:
        guard.check(p, "list_pending_approvals")
    assert info.value.code == "forbidden_scope"
    guard.check(p, "get_availability")
    with pytest.raises(McpDenied) as limited:
        guard.check(p, "search_doctors")  # 4th call within a minute
    assert limited.value.code == "rate_limited"
    clock.advance(timedelta(minutes=1, seconds=1))
    guard.check(p, "search_doctors")
    with factory() as s:
        reasons = {
            (a.action, a.reason)
            for a in s.scalars(select(AuditLog).where(AuditLog.actor_user_id == u.id))
        }
    assert ("mcp.list_pending_approvals.denied", "forbidden_scope") in reasons
    assert ("mcp.search_doctors.denied", "rate_limited") in reasons


def test_demo_token_cli(api_db_url: str, api_engine: Engine) -> None:
    from netracare.domain.clock import SystemClock
    from netracare.mcp.__main__ import main, mint_demo_token
    from netracare.security.tokens import decode_access_token

    settings = make_settings(api_db_url)
    token = mint_demo_token(settings, FRONTDESK.upper(), 30)
    assert mint_demo_token(settings, patient_email("P010"), 5)  # patients: @example.com
    claims = decode_access_token(token, settings, SystemClock().now_utc())
    assert claims.role is Role.FRONT_DESK
    for bad, why in (
        ("someone@gmail.com", "demo users"),
        ("ghost@netracare.example", "no active user"),
    ):
        with pytest.raises(ValueError, match=why):
            mint_demo_token(settings, bad, 30)
    with pytest.raises(ValueError, match="between 1 and 120"):
        mint_demo_token(settings, FRONTDESK, 500)
    prod = settings.model_copy(update={"environment": "production"})
    with pytest.raises(ValueError, match="production"):
        mint_demo_token(prod, FRONTDESK, 30)
    assert main(["token", "--email", "someone@gmail.com"]) == 2
