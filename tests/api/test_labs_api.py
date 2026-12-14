"""Lab orders over the API with the mock partner lab (in memory, over the real MCP client)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from netracare.db.models import LabOrder
from netracare.domain.clock import FixedClock
from netracare.labs.service import LabService
from netracare.mcp.lab_client import McpLabClient
from netracare.mcp.lab_server import CLINIC_CLIENT, build_lab_server
from netracare.mcp.lab_store import lab_engine, lab_sessions, seed_lab
from tests.fixtures_api import DOCTOR_EMAILS, FRONTDESK, Headers, make_settings, patient_email

NOW = datetime(2026, 11, 10, 3, 30, tzinfo=UTC)


@pytest.fixture
def with_lab(app: FastAPI) -> FastAPI:
    factory = lab_sessions(lab_engine(":memory:"))
    seed_lab(factory, NOW)
    server = build_lab_server(factory, FixedClock(NOW), bound=CLINIC_CLIENT)
    app.state.lab_port = McpLabClient(lambda: server)
    return app


def _order_id(db: Session, ref: str) -> str:
    oid = db.scalar(select(LabOrder.id).where(LabOrder.lab_order_ref == ref))
    assert oid is not None
    return oid


def test_patient_sees_own_orders_with_template_messages(
    with_lab: FastAPI, client: TestClient, login: Callable[..., Headers], db: Session
) -> None:
    h = login(patient_email("P010"))
    orders = client.get("/me/lab-orders", headers=h).json()
    assert {o["lab_order_ref"] for o in orders} == {"LAB-1001", "LAB-1002"}
    one = client.get(f"/me/lab-orders/{_order_id(db, 'LAB-1001')}", headers=h).json()
    assert one["status"] == "report_ready" and "will review it with you" in one["message"]
    assert "8.9" not in str(one) and "notes" not in one
    other = client.get(f"/me/lab-orders/{_order_id(db, 'LAB-1003')}", headers=h)
    assert other.status_code == 404  # another patient's order


def test_pickup_flow(
    with_lab: FastAPI, client: TestClient, login: Callable[..., Headers], db: Session
) -> None:
    h = login(patient_email("P010"))
    oid = _order_id(db, "LAB-1002")
    windows = client.get(f"/me/lab-orders/{oid}/pickup-windows", headers=h).json()["windows"]
    assert len(windows) == 3
    r = client.post(f"/me/lab-orders/{oid}/pickup", headers=h, json={"window_start": windows[0]})
    assert r.status_code == 200 and r.json()["status"] == "sample_scheduled"
    bad = client.post(
        f"/me/lab-orders/{_order_id(db, 'LAB-1001')}/pickup",
        headers=h,
        json={"window_start": windows[0]},
    )
    assert bad.status_code == 409 and bad.json()["error"]["code"] == "pickup_not_needed"


def test_lab_off_or_down_is_503_not_500(
    app: FastAPI, client: TestClient, login: Callable[..., Headers], db: Session
) -> None:
    h = login(patient_email("P010"))
    oid = _order_id(db, "LAB-1002")
    r = client.get(f"/me/lab-orders/{oid}/pickup-windows", headers=h)  # no lab configured
    assert r.status_code == 503 and r.json()["error"]["code"] == "lab_unavailable"
    stale = client.get(f"/me/lab-orders/{oid}", headers=h).json()
    assert stale["stale"] is True and "couldn't be reached" in stale["message"]


def test_staff_and_doctor_views(
    with_lab: FastAPI,
    client: TestClient,
    login: Callable[..., Headers],
    db: Session,
    api_db_url: str,
) -> None:
    assert len(client.get("/front-desk/lab-orders", headers=login(FRONTDESK)).json()) == 5
    doctor = login(DOCTOR_EMAILS["D2"])
    assert client.get("/doctors/me/lab-reports-ready", headers=doctor).json() == []
    LabService(db, FixedClock(NOW), make_settings(api_db_url), with_lab.state.lab_port).sync()
    db.commit()
    ready = client.get("/doctors/me/lab-reports-ready", headers=doctor).json()
    assert [o["lab_order_ref"] for o in ready] == ["LAB-1001"]


def test_chat_reaches_the_lab(
    with_lab: FastAPI, client: TestClient, login: Callable[..., Headers]
) -> None:
    """The chat route passes the app's lab port to the chat (live-demo regression)."""
    h = login(patient_email("P010"))
    sid = client.post("/chat/sessions", headers=h).json()["id"]
    r = client.post(
        f"/chat/sessions/{sid}/messages", headers=h, json={"text": "is my lab report ready?"}
    )
    reply = r.json()["reply"]
    assert "is ready" in reply and "couldn't be reached" not in reply
