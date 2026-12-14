"""Clinic-side lab orders against the mock partner lab (in memory, over the real MCP client):
visibility, whitelisting, pickups, sync and notifications. No result value ever enters."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import fields
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import Engine, inspect, select
from sqlalchemy.orm import Session, sessionmaker

from netracare.db.models import LabOrder, NotificationOutbox, User
from netracare.db.session import make_session_factory
from netracare.domain.clock import FixedClock
from netracare.domain.enums import LabOrderStatus, Role
from netracare.errors import NotFoundError
from netracare.labs.service import (
    LabRejected,
    LabService,
    LabStatusView,
    LabUnavailable,
    OrderView,
    map_status,
)
from netracare.mcp.lab_client import McpLabClient
from netracare.mcp.lab_server import CLINIC_CLIENT, build_lab_server
from netracare.mcp.lab_store import lab_engine, lab_sessions, seed_lab, set_status
from netracare.security.actors import load_current_user
from tests.fixtures_api import ADMIN, DOCTOR_EMAILS, FRONTDESK, make_settings, patient_email, pid

NOW = datetime(2026, 11, 10, 3, 30, tzinfo=UTC)


@pytest.fixture
def lab_factory() -> sessionmaker[Session]:
    factory = lab_sessions(lab_engine(":memory:"))
    seed_lab(factory, NOW)
    return factory


@pytest.fixture
def lab_port(lab_factory: sessionmaker[Session]) -> McpLabClient:
    server = build_lab_server(lab_factory, FixedClock(NOW), bound=CLINIC_CLIENT)
    return McpLabClient(lambda: server)


@pytest.fixture
def db(api_engine: Engine) -> Iterator[Session]:
    with make_session_factory(api_engine)() as s:
        yield s


def _actor(db: Session, email: str) -> Any:
    uid = db.scalar(select(User.id).where(User.email == email))
    assert uid is not None
    return load_current_user(db, uid)


def _svc(db: Session, api_db_url: str, lab: Any) -> LabService:
    return LabService(db, FixedClock(NOW), make_settings(api_db_url), lab)


def _order(db: Session, ref: str) -> LabOrder:
    o = db.scalar(select(LabOrder).where(LabOrder.lab_order_ref == ref))
    assert o is not None
    return o


def test_clinic_schema_has_no_result_columns(api_engine: Engine) -> None:
    cols = {c["name"] for c in inspect(api_engine).get_columns("lab_orders")}
    assert not {c for c in cols if any(w in c for w in ("value", "result", "note", "report_"))}
    assert {f.name for f in fields(OrderView)}.isdisjoint({"notes", "values", "result"})


def test_visibility_by_role(db: Session, api_db_url: str) -> None:
    svc = _svc(db, api_db_url, None)
    mine = svc.orders_for(_actor(db, patient_email("P010")))
    assert {o.lab_order_ref for o in mine} == {"LAB-1001", "LAB-1002"}
    with pytest.raises(NotFoundError):
        svc.get(_actor(db, patient_email("P010")), _order(db, "LAB-1003").id)  # P011's
    retina = svc.orders_for(_actor(db, DOCTOR_EMAILS["D2"]))
    assert {o.lab_order_ref for o in retina} == {"LAB-1001", "LAB-1003"}
    assert len(svc.orders_for(_actor(db, FRONTDESK))) == 5
    assert len(svc.orders_for(_actor(db, ADMIN))) == 5  # staff, statuses only


def test_status_refresh_whitelists_the_lab_payload(
    db: Session, api_db_url: str, lab_port: McpLabClient
) -> None:
    svc = _svc(db, api_db_url, lab_port)
    p = _actor(db, patient_email("P010"))
    order = _order(db, "LAB-1001")
    assert order.status is LabOrderStatus.PROCESSING  # seeded before any sync
    view = svc.status(p, order.id)
    assert view.status is LabOrderStatus.REPORT_READY and view.ready_at and not view.stale
    reply = svc.reply(view)
    assert "is ready" in reply and "Dr. Vikram Shetty" in reply
    assert "8.9" not in reply and "fine" not in reply  # neither the value nor the injected note


def test_lab_down_returns_last_known_status(db: Session, api_db_url: str) -> None:
    def boom() -> Any:
        raise ConnectionError("lab down")

    svc = _svc(db, api_db_url, McpLabClient(boom, timeout_s=2))
    view = svc.status(_actor(db, patient_email("P010")), _order(db, "LAB-1002").id)
    assert view.stale and view.status is LabOrderStatus.ORDERED
    assert "couldn't be reached" in svc.reply(view)
    with pytest.raises(LabUnavailable):
        svc.sync()


def test_unknown_lab_status_is_treated_as_processing() -> None:
    assert map_status("abducted_by_aliens") is LabOrderStatus.PROCESSING
    v = LabStatusView.from_lab({"status": "report_ready", "notes": "HbA1c 9", "values": {"x": 1}})
    assert v == LabStatusView(LabOrderStatus.REPORT_READY)


def test_pickup_windows_and_scheduling(
    db: Session, api_db_url: str, lab_port: McpLabClient
) -> None:
    svc = _svc(db, api_db_url, lab_port)
    p = _actor(db, patient_email("P010"))
    order = _order(db, "LAB-1002")
    windows = svc.pickup_windows(p, order.id)
    assert len(windows) == 3
    view = svc.schedule_pickup(p, order.id, windows[1])
    assert view.status is LabOrderStatus.SAMPLE_SCHEDULED
    assert view.pickup_window_start == windows[1]
    note = db.scalar(
        select(NotificationOutbox).where(NotificationOutbox.template == "lab_pickup_scheduled")
    )
    assert note is not None and "Lipid profile" in note.payload_json["body"]
    with pytest.raises(LabRejected) as info:  # the lab refuses a time it didn't offer
        svc.schedule_pickup(p, _order(db, "LAB-1001").id, windows[0])
    assert info.value.code == "pickup_not_needed"
    doctor = _actor(db, DOCTOR_EMAILS["D3"])
    with pytest.raises(NotFoundError):  # doctors don't book pickups
        svc.schedule_pickup(doctor, order.id, windows[2])


def test_sync_notifies_once_and_feeds_the_doctor_worklist(
    db: Session,
    api_db_url: str,
    lab_port: McpLabClient,
    lab_factory: sessionmaker[Session],
) -> None:
    svc = _svc(db, api_db_url, lab_port)
    first = svc.sync()
    assert first["notified"] == 1  # LAB-1001 was ready at the lab
    assert svc.sync() == {"events": 0, "updated": 0, "notified": 0}  # cursor: nothing new
    set_status(lab_factory, "LAB-1003", "report_ready", NOW)
    assert svc.sync()["notified"] == 1
    set_status(lab_factory, "LAB-1003", "report_ready", NOW)  # a duplicate event
    assert svc.sync()["notified"] == 0  # the patient is told once
    bodies = [
        n.payload_json["body"]
        for n in db.scalars(
            select(NotificationOutbox).where(NotificationOutbox.template == "lab_report_ready")
        )
    ]
    assert len(bodies) == 2 and all("will review it with you" in b for b in bodies)
    assert not any(v in b for b in bodies for v in ("8.9", "142", "fine"))
    worklist = svc.ready_for_review(_actor(db, DOCTOR_EMAILS["D2"]))
    assert {o.lab_order_ref for o in worklist} == {"LAB-1001", "LAB-1003"}
    assert svc.ready_for_review(_actor(db, DOCTOR_EMAILS["D1"])) == []
    assert {o.patient_id for o in worklist} == {pid("P010"), pid("P011")}
    assert _actor(db, DOCTOR_EMAILS["D2"]).role is Role.DOCTOR


def test_sync_job_cli(
    api_db_url: str,
    lab_port: McpLabClient,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from netracare.labs import jobs

    monkeypatch.setattr(jobs, "get_settings", lambda: make_settings(api_db_url))
    monkeypatch.setattr(jobs, "lab_port_for", lambda _s: None)
    assert jobs.main(["sync"]) == 2 and "labs are off" in capsys.readouterr().out
    monkeypatch.setattr(jobs, "lab_port_for", lambda _s: lab_port)
    assert jobs.main(["sync"]) == 0 and "1 patients notified" in capsys.readouterr().out

    def boom() -> Any:
        raise ConnectionError("down")

    monkeypatch.setattr(jobs, "lab_port_for", lambda _s: McpLabClient(boom, timeout_s=2))
    assert jobs.main(["sync"]) == 1
