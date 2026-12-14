"""The agent's tool gateway: MCP (default) vs direct must behave the same."""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import date
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from netracare.agents.booking import tools as bt
from netracare.agents.booking.state import AgentRuntime
from netracare.db.models import Appointment, AuditLog
from netracare.db.session import make_session_factory
from netracare.mcp.clinic_server import ClinicDeps
from netracare.mcp.gateway import DirectGateway, McpGateway, mcp_gateway_factory
from tests.fixtures_api import did, make_settings, patient_email, pid
from tests.helpers import MutableClock
from tests.unit.mcp.conftest import principal_for

FROM, TO = date(2026, 11, 12), date(2026, 11, 20)


@pytest.fixture
def session(api_engine: Engine) -> Iterator[Session]:
    with make_session_factory(api_engine)() as s:
        yield s
        s.rollback()


def _rt(session: Session, engine: Engine, api_db_url: str, clock: MutableClock) -> AgentRuntime:
    user = principal_for(engine, patient_email("P010")).user
    return AgentRuntime(session, clock, make_settings(api_db_url), user, "thread-1")


def _strip(r: bt.ToolResult) -> tuple[bool, Any, str | None]:
    return r.ok, r.data, r.error


def test_reads_match_the_direct_tools(
    clinic_deps: ClinicDeps,
    session: Session,
    api_engine: Engine,
    api_db_url: str,
    clock: MutableClock,
) -> None:
    rt = _rt(session, api_engine, api_db_url, clock)
    direct = DirectGateway(bt.ToolContext(session, clock, rt.settings, rt.actor, "thread-1"))
    with mcp_gateway_factory(clinic_deps)(rt) as mcp:
        for name, args in (
            ("search_doctors", {"specialty": "RETINA"}),
            ("search_doctors", {"name": "Dr Shetti"}),
            ("get_availability", {"doctor_id": did("D5"), "from_date": FROM, "to_date": TO}),
            ("get_availability", {"specialty": "GLAUCOMA", "from_date": FROM, "to_date": TO}),
            ("get_my_appointments", {}),
            ("get_my_appointments", {"patient_id": pid("P011")}),  # someone else's: refused
        ):
            assert _strip(getattr(mcp, name)(**args)) == _strip(getattr(direct, name)(**args)), name
    assert rt.tool_calls == [
        "search_doctors",
        "search_doctors",
        "get_availability",
        "get_availability",
        "get_my_appointments",
        "get_my_appointments",
    ]  # the same names the direct path records (the booking eval compares them)


def test_write_goes_preview_confirm_and_is_idempotent(
    clinic_deps: ClinicDeps,
    session: Session,
    api_engine: Engine,
    api_db_url: str,
    clock: MutableClock,
) -> None:
    rt = _rt(session, api_engine, api_db_url, clock)
    with mcp_gateway_factory(clinic_deps)(rt) as mcp:
        opt = mcp.get_availability(doctor_id=did("D5"), from_date=FROM, to_date=TO).data["options"][
            0
        ]
        args = {
            "patient_id": pid("P010"),
            "doctor_id": did("D5"),
            "slot_ids": opt["slot_ids"],
            "appt_type": "routine",
            "reason": "check-up",
            "proposal_id": "p-1",
        }
        first = mcp.book_appointment(**args)
        assert first.ok, first
        again = mcp.book_appointment(**args)  # the agent's retry after an internal error
        assert again.ok and again.data["appointment_id"] == first.data["appointment_id"]
    n = session.scalar(
        select(func.count()).select_from(Appointment).where(Appointment.patient_id == pid("P010"),
                                                           Appointment.reason_text == "check-up")
    )  # fmt: skip
    assert n == 1
    assert session.scalar(select(AuditLog).where(AuditLog.action == "mcp.confirm")) is not None
    session.commit()  # the gateway never commits: the agent's request does


class _Broken(McpGateway):
    def call(self, tool: str, args: dict[str, Any]) -> bt.ToolResult:  # type: ignore[override]
        from netracare.mcp.gateway import McpTransportError

        raise McpTransportError("down")


def test_transport_failure_reads_fall_back_writes_refuse(
    clinic_deps: ClinicDeps,
    session: Session,
    api_engine: Engine,
    api_db_url: str,
    clock: MutableClock,
) -> None:
    rt = _rt(session, api_engine, api_db_url, clock)
    ctx = bt.ToolContext(session, clock, rt.settings, rt.actor, "thread-1")
    gw = _Broken(clinic_deps, rt.actor, session, thread_id="t", calls=rt.tool_calls,
                 fallback=DirectGateway(ctx))  # fmt: skip
    assert gw.search_doctors(specialty="RETINA").ok  # served by the direct tools
    w = gw.cancel_appointment(appointment_id="x")
    assert not w.ok and w.error == "tool_unavailable"
    assert rt.tool_calls == ["search_doctors", "cancel_appointment"]


def test_needs_an_open_session(
    clinic_deps: ClinicDeps, session: Session, api_engine: Engine
) -> None:
    user = principal_for(api_engine, patient_email("P010")).user
    ctx = bt.ToolContext(session, clinic_deps.clock, clinic_deps.settings, user, "t")
    gw = McpGateway(
        clinic_deps, user, session, thread_id="t", calls=[], fallback=DirectGateway(ctx)
    )
    assert gw.search_doctors().ok  # not opened: falls back to direct


def test_overhead_per_call(
    clinic_deps: ClinicDeps,
    session: Session,
    api_engine: Engine,
    api_db_url: str,
    clock: MutableClock,
) -> None:
    rt = _rt(session, api_engine, api_db_url, clock)
    direct = DirectGateway(bt.ToolContext(session, clock, rt.settings, rt.actor, "t"))
    with mcp_gateway_factory(clinic_deps)(rt) as mcp:
        mcp.search_doctors()  # warm
        t0 = time.perf_counter()
        for _ in range(30):
            mcp.search_doctors()
        via_mcp = (time.perf_counter() - t0) / 30
    t0 = time.perf_counter()
    for _ in range(30):
        direct.search_doctors()
    via_direct = (time.perf_counter() - t0) / 30
    assert via_mcp - via_direct < 0.030, (via_mcp, via_direct)  # under 30 ms per call


def test_app_uses_mcp_by_default(app: FastAPI) -> None:
    assert app.state.booking_agent.gateway_factory is not None
