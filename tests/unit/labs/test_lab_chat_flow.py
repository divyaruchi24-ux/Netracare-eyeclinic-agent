"""LabChat branches with a scriptable fake lab: several orders, lab refusals and outages."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from netracare.db.models import LabOrder, User
from netracare.db.session import make_session_factory
from netracare.domain.clock import FixedClock
from netracare.domain.enums import LabOrderStatus
from netracare.labs.chat import LabChat
from netracare.labs.service import LabRejected, LabUnavailable
from netracare.security.actors import load_current_user
from tests.fixtures_api import ADMIN, make_settings, patient_email

NOW = datetime(2026, 11, 10, 3, 30, tzinfo=UTC)
W = [NOW + timedelta(hours=h) for h in (3, 5, 7)]


class FakeLab:
    def __init__(self) -> None:
        self.windows_error: Exception | None = None
        self.schedule_error: Exception | None = None

    def get_order_status(self, order_ref: str) -> dict[str, Any]:
        return {"status": "ordered"}

    def list_pickup_windows(self, order_ref: str) -> list[str]:
        if self.windows_error:
            raise self.windows_error
        return [w.isoformat() for w in W]

    def schedule_sample_pickup(self, order_ref: str, window_start: str) -> dict[str, Any]:
        if self.schedule_error:
            raise self.schedule_error
        return {"status": "sample_scheduled", "pickup_window_start": window_start}

    def list_report_events(self, after_id: int) -> list[dict[str, Any]]:
        return []


@pytest.fixture
def db(api_engine: Engine) -> Iterator[Session]:
    with make_session_factory(api_engine)() as s:
        yield s
        s.rollback()


def _actor(db: Session, email: str) -> Any:
    return load_current_user(db, str(db.scalar(select(User.id).where(User.email == email))))


def _chat(db: Session, api_db_url: str, lab: FakeLab) -> LabChat:
    return LabChat(db, FixedClock(NOW), make_settings(api_db_url), lab)


def test_two_orders_need_a_pickup_so_ask_which(db: Session, api_db_url: str) -> None:
    hba1c = db.scalar(select(LabOrder).where(LabOrder.lab_order_ref == "LAB-1001"))
    assert hba1c is not None
    hba1c.status = LabOrderStatus.ORDERED
    db.flush()
    chat, me = _chat(db, api_db_url, FakeLab()), _actor(db, patient_email("P010"))
    r = chat.status(me, wants_pickup=True)
    assert "Which test" in r.text and r.pending and r.pending["stage"] == "order"
    again = chat.continue_pickup(me, r.pending, "the blue one")
    assert again.pending == r.pending  # asked again
    picked = chat.continue_pickup(me, r.pending, "2")
    assert picked.pending and picked.pending["stage"] == "window"
    w = chat.continue_pickup(me, picked.pending, "hmm")  # not a choice: options again
    assert w.pending == picked.pending and "1." in w.text


def test_lab_refusals_and_outages_at_each_step(db: Session, api_db_url: str) -> None:
    lab = FakeLab()
    chat, me = _chat(db, api_db_url, lab), _actor(db, patient_email("P010"))
    lab.windows_error = LabRejected("pickup_not_needed")
    assert "No pickup is needed" in chat.status(me, wants_pickup=True).text
    lab.windows_error = None
    start = chat.status(me, wants_pickup=True)
    assert start.pending
    confirm = chat.continue_pickup(me, start.pending, "1")
    assert confirm.pending and confirm.pending["stage"] == "confirm"
    lab.schedule_error = LabUnavailable()
    assert "can't reach the lab" in chat.continue_pickup(me, confirm.pending, "yes").text
    lab.schedule_error = LabRejected("window_unavailable")
    offered = chat.continue_pickup(me, confirm.pending, "yes")  # window gone: offer again
    assert offered.pending and offered.pending["stage"] == "window"
    assert "haven't booked" in chat.continue_pickup(me, confirm.pending, "no").text
    assert "haven't booked" in chat.continue_pickup(me, start.pending, "stop").text


def test_interpretation_needs_a_patient_with_orders(db: Session, api_db_url: str) -> None:
    chat = _chat(db, api_db_url, FakeLab())
    assert chat.interpretation(None) is None
    assert chat.interpretation(_actor(db, ADMIN)) is None
    assert chat.interpretation(_actor(db, patient_email("P020"))) is None
    named = chat.interpretation(_actor(db, patient_email("P010")), "my lipid numbers")
    assert named and "Dr. Meera Iyer" in named


def test_unknown_lab_timestamps_are_ignored() -> None:
    from netracare.labs.service import LabStatusView

    v = LabStatusView.from_lab({"status": "report_ready", "ready_at": "yesterday-ish"})
    assert v.ready_at is None
