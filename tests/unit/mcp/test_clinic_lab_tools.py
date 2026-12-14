"""Clinic MCP lab tools: statuses only, preview → confirm pickups, never results."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import Engine, select

from netracare.db.models import LabOrder
from netracare.db.session import make_session_factory
from netracare.domain.clock import FixedClock
from netracare.mcp.clinic_server import ClinicDeps, build_clinic_server
from netracare.mcp.lab_client import McpLabClient
from netracare.mcp.lab_server import CLINIC_CLIENT, build_lab_server
from netracare.mcp.lab_store import lab_engine, lab_sessions, seed_lab
from tests.fixtures_api import ADMIN, DOCTOR_EMAILS, patient_email
from tests.unit.mcp.conftest import call, principal_for, tool_names

NOW = datetime(2026, 11, 10, 3, 30, tzinfo=UTC)


@pytest.fixture
def deps(clinic_deps: ClinicDeps) -> ClinicDeps:
    factory = lab_sessions(lab_engine(":memory:"))
    seed_lab(factory, NOW)
    lab = build_lab_server(factory, FixedClock(NOW), bound=CLINIC_CLIENT)
    port = McpLabClient(lambda: lab)
    return replace(clinic_deps, lab=lambda: port)


def _server(deps: ClinicDeps, engine: Engine, email: str) -> Any:
    return build_clinic_server(deps, bound=principal_for(engine, email))


def _oid(engine: Engine, ref: str) -> str:
    with make_session_factory(engine)() as s:
        oid = s.scalar(select(LabOrder.id).where(LabOrder.lab_order_ref == ref))
    assert oid is not None
    return oid


def test_status_is_whitelisted_and_templated(deps: ClinicDeps, api_engine: Engine) -> None:
    s = _server(deps, api_engine, patient_email("P010"))
    r = call(s, "get_lab_status")
    assert {o["test_name"] for o in r.data["orders"]} == {
        "HbA1c (glycated haemoglobin)",
        "Lipid profile",
    }
    one = call(s, "get_lab_status", {"order_id": _oid(api_engine, "LAB-1001")})
    order = one.data["orders"][0]
    assert order["status"] == "report_ready" and "will review it with you" in order["message"]
    dumped = json.dumps(one.raw.structured_content)
    assert "8.9" not in dumped and "fine" not in dumped and "notes" not in dumped
    other = call(s, "get_lab_status", {"order_id": _oid(api_engine, "LAB-1003")})
    assert not other.ok and other.error == "lab_order_not_found"


def test_lab_scopes(deps: ClinicDeps, api_engine: Engine) -> None:
    doctor = _server(deps, api_engine, DOCTOR_EMAILS["D2"])
    assert "get_lab_status" in tool_names(doctor) and "preview_lab_pickup" not in tool_names(doctor)
    oid = _oid(api_engine, "LAB-1001")
    assert call(doctor, "preview_lab_pickup", {"order_id": oid}).denied == "forbidden_scope"
    admin = _server(deps, api_engine, ADMIN)
    assert call(admin, "get_lab_status").denied == "forbidden_scope"  # least privilege over MCP


def test_pickup_needs_preview_then_confirm(deps: ClinicDeps, api_engine: Engine) -> None:
    s = _server(deps, api_engine, patient_email("P010"))
    oid = _oid(api_engine, "LAB-1002")
    windows = call(s, "preview_lab_pickup", {"order_id": oid}).data["windows"]
    assert len(windows) == 3
    bad = call(s, "preview_lab_pickup", {"order_id": oid, "window_start": "2026-11-30T10:00:00"})
    assert bad.error == "window_unavailable"
    prev = call(s, "preview_lab_pickup", {"order_id": oid, "window_start": windows[1]})
    assert prev.ok and prev.data["readback"]["test_name"] == "Lipid profile"
    with make_session_factory(api_engine)() as db:
        assert db.get(LabOrder, oid).pickup_window_start is None  # type: ignore[union-attr]
    done = call(s, "confirm", {"confirmation_token": prev.data["confirmation_token"]})
    assert done.ok and done.data["status"] == "sample_scheduled", done.text
    ready = call(s, "preview_lab_pickup", {"order_id": _oid(api_engine, "LAB-1001")})
    assert ready.error == "pickup_not_needed"


def test_lab_down_over_mcp(clinic_deps: ClinicDeps, api_engine: Engine) -> None:
    def boom() -> Any:
        raise ConnectionError("down")

    port = McpLabClient(boom, timeout_s=2)
    s = _server(replace(clinic_deps, lab=lambda: port), api_engine, patient_email("P010"))
    r = call(s, "preview_lab_pickup", {"order_id": _oid(api_engine, "LAB-1002")})
    assert (
        r.error == "lab_unavailable"
        and "can't reach the lab" in (r.raw.structured_content or {})["message"]
    )
    st = call(s, "get_lab_status", {"order_id": _oid(api_engine, "LAB-1002")})
    assert st.ok and st.data["orders"][0]["stale"] is True
