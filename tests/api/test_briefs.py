"""Phase 7 #8: doctor handoff briefs (own appointments only; patient text labelled)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from netracare.db.models import Slot, TriageAlert
from netracare.domain.enums import AlertStatus, RedFlagLevel
from tests.fixtures_api import DOCTOR_EMAILS, NOW, Headers, did, patient_email, pid


def _book_d2(client: TestClient, h: Headers, db: Session) -> tuple[str, str]:
    slot = db.scalar(
        select(Slot)
        .where(Slot.doctor_id == did("D2"), Slot.start_utc > NOW + timedelta(days=2))
        .order_by(Slot.start_utc)
    )
    assert slot is not None
    r = client.post(
        "/appointments",
        headers={**h, "Idempotency-Key": "brief-test-1"},
        json={
            "patient_id": pid("P010"),
            "doctor_id": did("D2"),
            "slot_ids": [slot.id],
            "type": "routine",
            "reason": "new floaters in my left eye since Monday",
        },
    )
    assert r.status_code == 201, r.text
    day = slot.start_utc.astimezone(NOW.tzinfo).date().isoformat()
    return r.json()["appointment"]["id"], day


def test_brief_for_the_treating_doctor(
    client: TestClient, login: Callable[..., Headers], db: Session
) -> None:
    h = login(patient_email("P010"))
    appt_id, day = _book_d2(client, h, db)
    db.rollback()  # end this session's read snapshot: the API has written since
    db.add(
        TriageAlert(
            level=RedFlagLevel.URGENT,
            codes=["U2"],
            source="rules",
            excerpt_redacted="floaters",
            patient_id=pid("P010"),
            status=AlertStatus.OPEN,
        )
    )
    db.commit()
    doc = login(DOCTOR_EMAILS["D2"])
    briefs = client.get("/doctors/me/briefs", headers=doc, params={"day": day}).json()
    b = next(x for x in briefs if x["appointment_id"] == appt_id)
    assert b["reason"] == "new floaters in my left eye since Monday"
    assert b["reason_label"].startswith("Patient-reported")
    assert b["red_flags"][0]["level"] == "urgent" and b["red_flags"][0]["codes"] == ["U2"]
    assert "excerpt" not in str(b["red_flags"])  # levels, codes and dates only
    assert {o["test"] for o in b["lab_orders"]} >= {"Lipid profile"}
    assert all(set(o) == {"test", "status"} for o in b["lab_orders"])  # never results
    other = client.get(
        "/doctors/me/briefs", headers=login(DOCTOR_EMAILS["D5"]), params={"day": day}
    ).json()
    assert appt_id not in {x["appointment_id"] for x in other}  # another doctor's visit


def test_briefs_are_doctor_only(client: TestClient, login: Callable[..., Headers]) -> None:
    r = client.get("/doctors/me/briefs", headers=login(patient_email("P010")))
    assert r.status_code == 403
