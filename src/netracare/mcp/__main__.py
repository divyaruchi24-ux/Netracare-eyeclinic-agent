"""`python -m netracare.mcp <command>`.

token --email E [--minutes N]   print a short-lived access token for a seeded demo user
                                (for Claude Code / Desktop: NETRACARE_MCP_TOKEN)
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence

from sqlalchemy import func, select

from netracare.config import Settings, get_settings
from netracare.db.models import User
from netracare.db.session import make_engine, make_session_factory
from netracare.domain.clock import SystemClock
from netracare.mcp.auth import Principal
from netracare.security.tokens import create_access_token

# RFC 2606 reserved names: the seeded demo users (staff *.example, patients @example.com),
# never a real mailbox.
DEMO_DOMAINS = (".example", "@example.com", "@example.org", "@example.net")


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m netracare.mcp")
    sub = p.add_subparsers(dest="cmd", required=True)
    tok = sub.add_parser("token", help="mint a short-lived access token for a demo user")
    tok.add_argument("--email", required=True)
    tok.add_argument("--minutes", type=int, default=60)
    srv = sub.add_parser("serve", help="run an MCP server")
    srv.add_argument("server", choices=["clinic", "lab"])
    sub.add_parser("seed-lab", help="create the mock lab's database with the demo orders")
    adv = sub.add_parser("lab-status", help="advance a mock lab order (demo)")
    adv.add_argument("order_ref")
    adv.add_argument("status")
    return p


def mint_demo_token(settings: Settings, email: str, minutes: int) -> str:
    """Raises ValueError when refused (production, a non-demo or unknown/inactive user)."""
    if settings.environment == "production":
        raise ValueError("refused: demo tokens are never minted in production")
    email = email.strip().lower()
    if not email.endswith(DEMO_DOMAINS):
        raise ValueError("refused: only seeded demo users (reserved example domains) get tokens")
    if not 1 <= minutes <= 120:
        raise ValueError("--minutes must be between 1 and 120")
    factory = make_session_factory(make_engine(settings.database_url))
    with factory() as s:
        user = s.scalar(select(User).where(func.lower(User.email) == email))
        if user is None or not user.is_active:
            raise ValueError(f"no active user {email}")
        uid, role = user.id, user.role
    scoped = settings.model_copy(update={"access_token_minutes": minutes})
    return create_access_token(uid, role, scoped, SystemClock().now_utc())


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    settings = get_settings()
    if args.cmd == "token":
        try:
            print(mint_demo_token(settings, args.email, args.minutes))
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        return 0
    if args.cmd == "serve":  # pragma: no cover - long-running processes (tested in-memory)
        return serve_clinic_stdio() if args.server == "clinic" else serve_lab_http(settings)
    if args.cmd in ("seed-lab", "lab-status"):
        from netracare.mcp.lab_store import lab_engine, lab_sessions, seed_lab, set_status

        factory = lab_sessions(lab_engine(settings.lab_partner_db_path))
        now = SystemClock().now_utc()
        if args.cmd == "seed-lab":
            print(f"mock lab: {seed_lab(factory, now)} demo orders added")
            return 0
        try:
            set_status(factory, args.order_ref, args.status, now)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        print(f"{args.order_ref} -> {args.status}")
        return 0
    return 2  # pragma: no cover - argparse rejects unknown commands


def serve_lab_http(settings: Settings) -> int:  # pragma: no cover - a long-running process
    import contextlib

    import uvicorn
    from mcp.server.transport_security import TransportSecuritySettings

    from netracare.mcp.lab_server import build_lab_server
    from netracare.mcp.lab_store import lab_engine, lab_sessions, seed_lab

    token = settings.lab_mcp_token.get_secret_value() if settings.lab_mcp_token else ""
    if not token:
        print("set LAB_MCP_TOKEN in .env (any long random string)", file=sys.stderr)
        return 2
    factory = lab_sessions(lab_engine(settings.lab_partner_db_path))
    seed_lab(factory, SystemClock().now_utc())
    server = build_lab_server(factory, SystemClock(), token=token)
    port = settings.lab_mcp_port
    app = server.streamable_http_app(
        json_response=True,
        stateless_http=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=[f"localhost:{port}", f"127.0.0.1:{port}"],
            allowed_origins=[],
        ),
    )

    @contextlib.asynccontextmanager
    async def lifespan(_app: object):  # type: ignore[no-untyped-def]
        async with server.session_manager.run():
            yield

    app.router.lifespan_context = lifespan
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
    return 0


def stdio_principal(settings: Settings, token: str | None) -> Principal:
    """The user a stdio server acts as. Raises ValueError without a valid token: there is no
    anonymous fallback."""
    from netracare.mcp.auth import principal_for_token

    if not token:
        raise ValueError("set NETRACARE_MCP_TOKEN (python -m netracare.mcp token --email ...)")
    factory = make_session_factory(make_engine(settings.database_url))
    principal = principal_for_token(token, factory, settings, SystemClock())
    if principal is None:
        raise ValueError("NETRACARE_MCP_TOKEN is invalid or expired; mint a new one")
    return principal


def serve_clinic_stdio() -> int:  # pragma: no cover - a long-running process
    os.environ["NETRACARE_LOG_STREAM"] = "stderr"  # stdout carries the MCP protocol
    from netracare.api.main import create_app
    from netracare.api.mcp_mount import clinic_deps_for
    from netracare.mcp.clinic_server import build_clinic_server

    settings = get_settings()
    try:
        principal = stdio_principal(settings, os.environ.get("NETRACARE_MCP_TOKEN"))
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    app = create_app(settings)
    build_clinic_server(clinic_deps_for(app.state), bound=principal).run()
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
