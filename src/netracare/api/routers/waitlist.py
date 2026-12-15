"""The smart waitlist (Phase 7, #5): patients join and accept offers; the front desk offers."""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, Path
from pydantic import Field

from netracare.api.deps import ClockDep, DbSession, SettingsDep
from netracare.api.schemas.common import Schema
from netracare.api.security import PatientUserDep, StaffUserDep
from netracare.db.models import WaitlistEntry
from netracare.domain.enums import AppointmentType, WaitlistStatus
from netracare.services.waitlist_service import JoinCommand, WaitlistService

router = APIRouter(tags=["waitlist"])
EntryId = Annotated[str, Path(max_length=36)]


class WaitlistIn(Schema):
    patient_id: str = Field(max_length=36)
    from_date: date
    to_date: date
    appt_type: AppointmentType = AppointmentType.ROUTINE
    doctor_id: str | None = Field(default=None, max_length=36)
    specialty_code: str | None = Field(default=None, max_length=32)


class WaitlistOut(Schema):
    id: str
    patient_id: str
    doctor_id: str | None
    specialty_code: str | None
    from_date: date
    to_date: date
    appt_type: AppointmentType
    status: WaitlistStatus
    offered_slot_ids: list[str]
    offer_expires_at: datetime | None
    appointment_id: str | None


class OptionOut(Schema):
    doctor_id: str
    start_utc: datetime
    slot_ids: list[str]


class QueueItemOut(Schema):
    entry: WaitlistOut
    options: list[OptionOut]


class OfferIn(Schema):
    slot_ids: list[str] = Field(min_length=1, max_length=4)


def _out(e: WaitlistEntry) -> WaitlistOut:
    return WaitlistOut.model_validate(e, from_attributes=True)


@router.post("/me/waitlist", status_code=201)
def join(
    body: WaitlistIn, user: PatientUserDep, db: DbSession, clock: ClockDep, settings: SettingsDep
) -> WaitlistOut:
    svc = WaitlistService(db, clock, settings)
    return _out(svc.join(user, JoinCommand(**body.model_dump())))


@router.get("/me/waitlist")
def mine(
    user: PatientUserDep, db: DbSession, clock: ClockDep, settings: SettingsDep
) -> list[WaitlistOut]:
    return [_out(e) for e in WaitlistService(db, clock, settings).mine(user)]


@router.post("/me/waitlist/{entry_id}/accept")
def accept(
    entry_id: EntryId, user: PatientUserDep, db: DbSession, clock: ClockDep, settings: SettingsDep
) -> WaitlistOut:
    """The patient's explicit yes to an offered time: books it under the normal rules."""
    return _out(WaitlistService(db, clock, settings).accept(user, entry_id))


@router.post("/me/waitlist/{entry_id}/leave")
def leave(
    entry_id: EntryId, user: PatientUserDep, db: DbSession, clock: ClockDep, settings: SettingsDep
) -> WaitlistOut:
    return _out(WaitlistService(db, clock, settings).leave(user, entry_id))


@router.get("/front-desk/waitlist")
def queue(
    user: StaffUserDep, db: DbSession, clock: ClockDep, settings: SettingsDep
) -> list[QueueItemOut]:
    """Waiting patients (oldest first) with the free times that match each one right now."""
    items = WaitlistService(db, clock, settings).queue()
    return [
        QueueItemOut(
            entry=_out(e),
            options=[
                OptionOut(doctor_id=o.doctor_id, start_utc=o.start_utc, slot_ids=list(o.slot_ids))
                for o in opts
            ],
        )
        for e, opts in items
    ]


@router.post("/front-desk/waitlist/{entry_id}/offer")
def offer(
    entry_id: EntryId,
    body: OfferIn,
    user: StaffUserDep,
    db: DbSession,
    clock: ClockDep,
    settings: SettingsDep,
) -> WaitlistOut:
    """Offer a free time to this patient (the staff approval); it holds for 2 hours."""
    return _out(WaitlistService(db, clock, settings).offer(user, entry_id, body.slot_ids))
