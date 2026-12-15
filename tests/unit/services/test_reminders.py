"""Phase 7 #6: reminders with pre-visit preparation (deterministic, idempotent)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from netracare.agents.booking import tools as bt
from netracare.db.models import Appointment, NotificationOutbox, Slot, User
from netracare.db.session import make_session_factory
from netracare.domain.enums import AppointmentStatus, AppointmentType
from netracare.security.actors import load_current_user
from netracare.services.reminders import BRING, DILATION, LENS_PAUSE, ReminderService, prep_lines
from tests.fixtures_api import NOW, did, make_settings, patient_email, pid
from tests.helpers import MutableClock


@pytest.fixture
def db(api_engine: Engine) -> Iterator[Session]:
    with make_session_factory(api_engine)() as s:
        yield s
        s.rollback()


def _book(db: Session, api_db_url: str, code: str, appt_type: str, days: int) -> Appointment:
    uid = db.scalar(select(User.id).where(User.email == patient_email("P010")))
    actor = load_current_user(db, str(uid))
    slot = db.scalar(
        select(Slot)
        .where(Slot.doctor_id == did(code), Slot.start_utc > NOW + timedelta(days=days))
        .order_by(Slot.start_utc)
    )
    assert slot is not None
    slots = [slot.id]
    if appt_type in ("new_patient", "surgery_consult"):  # 30-minute visits: two slots
        nxt = db.scalar(
            select(Slot).where(Slot.doctor_id == did(code), Slot.start_utc == slot.end_utc)
        )
        assert nxt is not None
        slots.append(nxt.id)
    ctx = bt.ToolContext(db, MutableClock(NOW), make_settings(api_db_url), actor, "t")  # type: ignore[arg-type]
    r = bt.book_appointment(
        ctx,
        patient_id=pid("P010"),
        doctor_id=did(code),
        slot_ids=slots,
        appt_type=appt_type,
        proposal_id=f"r-{code}-{days}",
    )
    assert r.ok, r
    appt = db.get(Appointment, r.data["appointment_id"])
    assert appt is not None
    appt.status = AppointmentStatus.CONFIRMED  # (some types need approval first)
    db.flush()
    return appt


def _sent(db: Session, appt: Appointment) -> list[dict[str, Any]]:
    return [
        {"template": n.template, "body": n.payload_json["body"]}
        for n in db.scalars(select(NotificationOutbox).order_by(NotificationOutbox.created_at))
        if (n.payload_json or {}).get("appointment_id") == appt.id
        and n.template.startswith("reminder_")
    ]


def test_prep_rules() -> None:
    assert prep_lines(AppointmentType.NEW_PATIENT, "GENERAL") == [DILATION, BRING]
    assert prep_lines(AppointmentType.ROUTINE, "RETINA") == [DILATION, BRING]
    assert prep_lines(AppointmentType.SURGERY_CONSULT, "CORNEA") == [LENS_PAUSE, BRING]
    assert prep_lines(AppointmentType.ROUTINE, "PEDIATRIC") == [BRING]


def test_day_then_hours_reminders_are_sent_once(db: Session, api_db_url: str) -> None:
    appt = _book(db, api_db_url, "D2", "routine", 3)  # retina: dilation prep
    settings = make_settings(api_db_url)
    clock = MutableClock(appt.start_utc - timedelta(days=3))
    svc = ReminderService(db, clock, settings)
    assert svc.run()["reminder_day"] == 0  # too early
    clock.set(appt.start_utc - timedelta(hours=20))
    assert svc.run()["reminder_day"] == 1
    assert svc.run()["reminder_day"] == 0  # idempotent
    clock.set(appt.start_utc - timedelta(minutes=90))
    assert svc.run()["reminder_hours"] == 1
    sent = _sent(db, appt)
    assert [s["template"] for s in sent] == ["reminder_day", "reminder_hours"]
    assert "do not drive" in sent[0]["body"] and "Vikram Shetty" in sent[0]["body"]
    assert "reminder_week" not in {s["template"] for s in sent}  # no early prep needed


def test_week_ahead_contact_lens_reminder(db: Session, api_db_url: str) -> None:
    appt = _book(db, api_db_url, "D1", "surgery_consult", 7)  # cornea consult
    clock = MutableClock(appt.start_utc - timedelta(days=6, hours=12))
    svc = ReminderService(db, clock, make_settings(api_db_url))
    assert svc.run()["reminder_week"] == 1
    body = _sent(db, appt)[0]["body"]
    assert "soft lenses 1 week" in body and "prepare early" in body


def test_cancelled_appointments_get_nothing(db: Session, api_db_url: str) -> None:
    appt = _book(db, api_db_url, "D3", "routine", 2)
    appt.status = AppointmentStatus.CANCELLED
    db.flush()
    clock = MutableClock(appt.start_utc - timedelta(hours=10))
    assert sum(ReminderService(db, clock, make_settings(api_db_url)).run().values()) == 0
