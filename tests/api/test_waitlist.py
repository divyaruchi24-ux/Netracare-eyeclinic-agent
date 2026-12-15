"""Phase 7 #5: the smart waitlist (staff offer = approval; patient accepts; normal booking)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from netracare.db.models import NotificationOutbox
from tests.fixtures_api import FRONTDESK, Headers, did, patient_email, pid
from tests.helpers import MutableClock

RANGE = {"from_date": "2026-11-16", "to_date": "2026-11-20"}


def _join(client: TestClient, h: Headers, **kw: str) -> dict[str, object]:
    body = {"patient_id": pid("P010"), "doctor_id": did("D5"), **RANGE, **kw}
    r = client.post("/me/waitlist", headers=h, json=body)
    assert r.status_code == 201, r.text
    return r.json()


def test_join_offer_accept_books_through_the_normal_rules(
    client: TestClient, login: Callable[..., Headers], db: Session
) -> None:
    me, desk = login(patient_email("P010")), login(FRONTDESK)
    entry = _join(client, me)
    assert client.get("/me/waitlist", headers=me).json()[0]["status"] == "waiting"
    queue = client.get("/front-desk/waitlist", headers=desk).json()
    item = next(q for q in queue if q["entry"]["id"] == entry["id"])
    assert item["options"], "matching free times are listed for the front desk"
    slot_ids = item["options"][0]["slot_ids"]
    off = client.post(
        f"/front-desk/waitlist/{entry['id']}/offer", headers=desk, json={"slot_ids": slot_ids}
    ).json()
    assert off["status"] == "offered" and off["offered_slot_ids"] == slot_ids
    note = db.scalar(
        select(NotificationOutbox).where(NotificationOutbox.template == "waitlist_offer")
    )
    assert note is not None and "within 2 hours" in note.payload_json["body"]
    done = client.post(f"/me/waitlist/{entry['id']}/accept", headers=me).json()
    assert done["status"] == "booked" and done["appointment_id"]
    appt = client.get(f"/appointments/{done['appointment_id']}", headers=me).json()
    assert appt["doctor"]["id"] == did("D5")
    again = client.post(f"/me/waitlist/{entry['id']}/accept", headers=me)
    assert again.status_code == 409 and again.json()["error"]["code"] == "no_offer"


def test_offer_expires_and_taken_slots_keep_the_place(
    client: TestClient, login: Callable[..., Headers], clock: MutableClock
) -> None:
    me, desk = login(patient_email("P010")), login(FRONTDESK)
    entry = _join(client, me)
    item = next(
        q
        for q in client.get("/front-desk/waitlist", headers=desk).json()
        if q["entry"]["id"] == entry["id"]
    )
    slot_ids = item["options"][0]["slot_ids"]
    client.post(
        f"/front-desk/waitlist/{entry['id']}/offer", headers=desk, json={"slot_ids": slot_ids}
    )
    clock.advance(timedelta(hours=3))
    late = client.post(f"/me/waitlist/{entry['id']}/accept", headers=login(patient_email("P010")))
    assert late.status_code == 409 and late.json()["error"]["code"] == "offer_expired"
    desk = login(FRONTDESK)
    assert (
        client.get("/me/waitlist", headers=login(patient_email("P010"))).json()[0]["status"]
        == "waiting"
    )
    # someone else takes the time between the offer and the accept
    client.post(
        f"/front-desk/waitlist/{entry['id']}/offer", headers=desk, json={"slot_ids": slot_ids}
    )
    other = login(patient_email("P011"))
    r = client.post(
        "/appointments",
        headers={**other, "Idempotency-Key": "taken-slot-1"},
        json={
            "patient_id": pid("P011"),
            "doctor_id": did("D5"),
            "slot_ids": slot_ids,
            "type": "routine",
        },
    )
    assert r.status_code == 201, r.text
    fail = client.post(f"/me/waitlist/{entry['id']}/accept", headers=login(patient_email("P010")))
    assert fail.status_code == 409 and fail.json()["error"]["code"] == "offer_unavailable"
    status = client.get("/me/waitlist", headers=login(patient_email("P010"))).json()[0]["status"]
    assert status == "waiting"  # back in line, not lost


def test_validation_access_and_leaving(client: TestClient, login: Callable[..., Headers]) -> None:
    me = login(patient_email("P010"))
    r = client.post(
        "/me/waitlist",
        headers=me,
        json={"patient_id": pid("P011"), "doctor_id": did("D5"), **RANGE},
    )
    assert r.status_code == 404  # someone else's patient record
    r = client.post("/me/waitlist", headers=me, json={"patient_id": pid("P010"), **RANGE})
    assert r.json()["error"]["code"] == "doctor_or_specialty_required"
    r = client.post(
        "/me/waitlist",
        headers=me,
        json={
            "patient_id": pid("P010"),
            "doctor_id": did("D5"),
            "from_date": "2026-11-20",
            "to_date": "2026-11-16",
        },
    )
    assert r.json()["error"]["code"] == "invalid_dates"
    entry = _join(client, me, specialty_code="RETINA", doctor_id="")  # type: ignore[arg-type]
    left = client.post(f"/me/waitlist/{entry['id']}/leave", headers=me).json()
    assert left["status"] == "cancelled" and client.get("/me/waitlist", headers=me).json() == []
    stranger = login(patient_email("P011"))
    assert client.post(f"/me/waitlist/{entry['id']}/accept", headers=stranger).status_code == 404
