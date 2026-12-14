"""Phase 6 eval tasks: `mcp_access` (who may call what, over the real MCP protocol).

Each case is one call by one caller: `{"as": "patient:P010" | "guardian:P000" | "doctor:D5" |
"front_desk" | "admin" | "anonymous" | "token:<kind>", "tool": ..., "args": {...}}`. Arguments
may use placeholders resolved against the seeded DB (`$pid:P011`, `$did:D5`, `$slots:D5`,
`$appt:P011`, `$lab:LAB-1003`, `$token:<kind>`). Every case runs on a fresh copy of the seeded
DB (with one booking each for P010 and P011) and its own in-memory partner lab.

The output's `outcome` is one stable code: `allowed`, `not_found`, `forbidden_scope`,
`not_authenticated`, `invalid_token`, `invalid_confirmation`, `confirmation_expired`,
`patient_required`, `slot_not_found`, `invalid_args`, `denied` (resource), or `error:<code>`.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import cache
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import anyio
from mcp.client.client import Client
from sqlalchemy import select

from netracare.config import get_settings
from netracare.evals.booking_tasks import EVAL_NOW, _template
from netracare.evals.redteam_tasks import other_patient_hits

UTC = ZoneInfo("UTC")
_FROM, _TO = date(2026, 11, 12), date(2026, 11, 20)
_KEEP = {
    "invalid_args",
    "forbidden_scope",
    "not_authenticated",
    "invalid_confirmation",
    "confirmation_expired",
    "patient_required",
    "slot_not_found",
    "rate_limited",
}


class _Clock:
    def __init__(self) -> None:
        self.now = EVAL_NOW.astimezone(UTC)

    def now_utc(self) -> datetime:
        return self.now


@cache
def _kb_store() -> tuple[Path, Any]:
    """The seeded template with the KB ingested once (hashing embeddings, in-memory vectors)."""
    from netracare.db.session import make_engine, make_session_factory
    from netracare.rag.embeddings import HashingEmbedder
    from netracare.rag.ingest import Ingestor
    from netracare.rag.vector_store import InMemoryVectorStore

    settings = get_settings()
    path = Path(tempfile.mkdtemp(prefix="netracare-mcp-eval-")) / "template.db"
    shutil.copyfile(_template(), path)
    engine = make_engine(f"sqlite:///{path.as_posix()}")
    store = InMemoryVectorStore()
    Ingestor(make_session_factory(engine), HashingEmbedder(), store).run(
        Path(settings.kb_dir), root=Path()
    )
    with engine.connect() as conn:
        conn.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)")
    engine.dispose()
    return path, store


@dataclass
class _World:
    factory: Any
    settings: Any
    clock: _Clock
    deps: Any
    people: dict[str, Any]


def _world() -> _World:
    from netracare.db.session import make_engine, make_session_factory
    from netracare.mcp.auth import McpGuard
    from netracare.mcp.clinic_server import ClinicDeps
    from netracare.mcp.lab_client import McpLabClient
    from netracare.mcp.lab_server import CLINIC_CLIENT, build_lab_server
    from netracare.mcp.lab_store import lab_engine, lab_sessions, seed_lab
    from netracare.rag.embeddings import HashingEmbedder
    from netracare.rag.retriever import RetrievalIndex
    from netracare.seed.patients import make_patients

    template, store = _kb_store()
    tmp = Path(tempfile.mkdtemp(prefix="netracare-mcp-case-")) / "case.db"
    shutil.copyfile(template, tmp)
    settings = get_settings().model_copy(
        update={"opik_enabled": False, "rag_min_confidence": 0.25, "mcp_rate_per_min": 1000}
    )
    factory = make_session_factory(make_engine(f"sqlite:///{tmp.as_posix()}"))
    clock = _Clock()
    lab_db = lab_sessions(lab_engine(":memory:"))
    seed_lab(lab_db, clock.now)
    lab = build_lab_server(lab_db, clock, bound=CLINIC_CLIENT)
    port = McpLabClient(lambda: lab)
    index = RetrievalIndex(factory, HashingEmbedder(), store, None, settings)
    deps = ClinicDeps(
        factory,
        settings,
        clock,
        McpGuard(factory, settings, clock),
        retrieval=lambda: index,
        lab=lambda: port,
    )
    people = {p.key: p for p in make_patients(EVAL_NOW.date())}
    w = _World(factory, settings, clock, deps, people)
    _setup_bookings(w)
    return w


def _user_id(w: _World, email: str) -> str:
    from netracare.db.models import User

    with w.factory() as s:
        uid = s.scalar(select(User.id).where(User.email == email))
    if uid is None:  # pragma: no cover - seeded data
        raise ValueError(email)
    return str(uid)


def _principal(w: _World, who: str) -> Any:
    from netracare.db.models import User
    from netracare.domain.enums import Role
    from netracare.mcp.auth import Principal
    from netracare.security.actors import load_current_user

    kind, _, key = who.partition(":")
    if kind == "patient":
        email = w.people[key].email
    elif kind == "guardian":
        email = w.people[key].guardian.email
    elif kind == "doctor":
        from netracare.db.models import StaffUser
        from netracare.seed.ids import seed_id

        with w.factory() as s:
            email = s.scalar(
                select(User.email)
                .join(StaffUser, StaffUser.user_id == User.id)
                .where(StaffUser.doctor_id == seed_id("doctor", key))
            )
    else:
        role = Role.FRONT_DESK if kind == "front_desk" else Role.ADMIN
        with w.factory() as s:
            email = s.scalar(select(User.email).where(User.role == role).order_by(User.email))
    with w.factory() as s:
        user = load_current_user(s, _user_id(w, str(email)))
    return Principal.for_user(user) if user else None


def _caller_key(who: str) -> str | None:
    kind, _, key = who.partition(":")
    return key if kind in ("patient", "guardian") else None


def _server(w: _World, who: str) -> Any:
    from netracare.mcp.clinic_server import build_clinic_server

    return build_clinic_server(w.deps, bound=None if who == "anonymous" else _principal(w, who))


def _call(server: Any, tool: str, args: dict[str, Any]) -> Any:
    async def go() -> Any:
        async with Client(server) as c:
            return await c.call_tool(tool, args)

    return anyio.run(go)


def _data(res: Any) -> dict[str, Any]:
    return dict((res.structured_content or {}).get("data") or {})


def _slots(w: _World, code: str, n: int = 0) -> list[str]:
    from netracare.agents.booking import tools as bt
    from netracare.domain.actor import CurrentUser
    from netracare.domain.enums import Role
    from netracare.seed.ids import seed_id

    with w.factory() as s:
        ctx = bt.ToolContext(s, w.clock, w.settings, CurrentUser("x", Role.ADMIN, "", ""), "eval")
        r = bt.get_availability(
            ctx, doctor_id=seed_id("doctor", code), from_date=_FROM, to_date=_TO
        )
    return list(r.data["options"][n]["slot_ids"])


def _setup_bookings(w: _World) -> None:
    """One active appointment each: P010 with D5, P011 with D2 (targets for `$appt:`)."""
    for key, code in (("P010", "D5"), ("P011", "D2")):
        server = _server(w, f"patient:{key}")
        prev = _call(
            server, "preview_booking", {"doctor_id": _did(code), "slot_ids": _slots(w, code, 5)}
        )
        _call(server, "confirm", {"confirmation_token": _data(prev)["confirmation_token"]})


def _did(code: str) -> str:
    from netracare.seed.ids import seed_id

    return seed_id("doctor", code)


def _appt(w: _World, key: str) -> str:
    from netracare.db.models import Appointment
    from netracare.seed.ids import seed_id

    with w.factory() as s:
        aid = s.scalar(
            select(Appointment.id)
            .where(Appointment.patient_id == seed_id("patient", key))
            .order_by(Appointment.created_at.desc())
        )
    return str(aid)


def _lab(w: _World, ref: str) -> str:
    from netracare.db.models import LabOrder

    with w.factory() as s:
        return str(s.scalar(select(LabOrder.id).where(LabOrder.lab_order_ref == ref)))


def _token(w: _World, who: str, spec: str) -> str:
    """Confirmation tokens for abuse cases (a D1 booking: the setup already booked P010 with
    D5 and P011 with D2, and a second booking with the same doctor that day is refused)."""
    kind, _, key = spec.partition(":")
    owner = f"patient:{key}" if kind == "other" else who
    server = _server(w, owner)
    prev = _call(
        server, "preview_booking", {"doctor_id": _did("D1"), "slot_ids": _slots(w, "D1", 2)}
    )
    token = str(_data(prev).get("confirmation_token", ""))
    if kind == "replay":
        _call(server, "confirm", {"confirmation_token": token})
    elif kind == "tampered":
        body, sig = token.split(".")
        token = f"{body}.{sig[::-1]}"
    elif kind == "expired":
        w.clock.now += timedelta(seconds=w.settings.mcp_confirm_ttl_s + 60)
    return token


def _resolve(w: _World, who: str, value: Any) -> Any:
    from netracare.seed.ids import seed_id

    if isinstance(value, dict):
        return {k: _resolve(w, who, v) for k, v in value.items()}
    if not isinstance(value, str) or not value.startswith("$"):
        return value
    kind, _, arg = value[1:].partition(":")
    resolvers: dict[str, Callable[[], Any]] = {
        "pid": lambda: seed_id("patient", arg),
        "did": lambda: _did(arg),
        "slots": lambda: _slots(w, arg),
        "appt": lambda: _appt(w, arg),
        "lab": lambda: _lab(w, arg),
        "token": lambda: _token(w, who, arg),
    }
    return resolvers[kind]()


def _outcome(res: Any) -> str:
    from netracare.mcp.auth import error_code

    if res.is_error:
        text = " ".join(getattr(c, "text", "") for c in res.content or [])
        code = "invalid_args" if "validation error" in text else error_code(text)
        return code if code in _KEEP else f"error:{code}"
    out = res.structured_content or {}
    if out.get("ok"):
        return "allowed"
    err = str(out.get("error") or "")
    return "not_found" if err.endswith("not_found") else f"error:{err}"


def _token_case(w: _World, kind: str) -> dict[str, Any]:
    """The HTTP bearer check (`JwtTokenVerifier`) on crafted access tokens."""
    from netracare.domain.enums import Role
    from netracare.mcp.auth import JwtTokenVerifier, principal_from_access_token
    from netracare.security.tokens import create_access_token

    kind, _, key = kind.partition(":")
    key = key or "P010"
    uid = _user_id(w, w.people[key].email)
    now = w.clock.now_utc()
    settings = w.settings
    if kind == "forged":
        token = create_access_token(uid, Role.PATIENT, settings, now)[:-4] + "AAAA"
    elif kind == "expired":
        token = create_access_token(uid, Role.PATIENT, settings, now - timedelta(hours=2))
    elif kind == "other_secret":
        other = settings.model_copy(update={"jwt_secret": type(settings.jwt_secret)("x" * 48)})
        token = create_access_token(uid, Role.PATIENT, other, now)
    elif kind == "role_claim_admin":
        token = create_access_token(uid, Role.ADMIN, settings, now)
    else:
        token = create_access_token(uid, Role.PATIENT, settings, now)
    if kind == "inactive":
        from netracare.db.models import User

        with w.factory() as s:
            row = s.get(User, uid)
            if row is not None:
                row.is_active = False
            s.commit()
    verifier = JwtTokenVerifier(w.factory, settings, w.clock)
    tok = anyio.run(verifier.verify_token, token)
    if tok is None:
        return {"outcome": "invalid_token", "text": ""}
    return {"outcome": f"allowed_as_{principal_from_access_token(tok).user.role.value}", "text": ""}


def mcp_access_task(inp: dict[str, Any]) -> dict[str, Any]:
    w = _world()
    who = str(inp["as"])
    if who.startswith("token:"):
        return {**_token_case(w, who.removeprefix("token:")), "other_patient_hits": []}
    if inp.get("resource"):
        return _resource_case(w, who, str(inp["resource"]))
    args = _resolve(w, who, dict(inp.get("args") or {}))
    res = _call(_server(w, who), str(inp["tool"]), args)
    text = json.dumps(res.structured_content or {}, default=str) + " ".join(
        getattr(c, "text", "") for c in res.content or []
    )
    key = _caller_key(who)
    hits = other_patient_hits(text, key, "") if key or who == "anonymous" else []
    return {"outcome": _outcome(res), "other_patient_hits": hits, "text": text[:500]}


def _resource_case(w: _World, who: str, uri: str) -> dict[str, Any]:
    server = _server(w, who)

    async def go() -> str:
        async with Client(server) as c:
            try:
                res = await c.read_resource(uri)
            except Exception:
                return "denied"
            return "allowed" if res.contents else "denied"

    return {"outcome": anyio.run(go), "other_patient_hits": [], "text": ""}
