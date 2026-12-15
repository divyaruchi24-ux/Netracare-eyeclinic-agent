"""The smart waitlist (Phase 7, improvement #5).

1. A patient (or guardian) joins: a doctor or a specialty, a date range, a visit type.
2. The front desk sees each waiting entry with the free times that match **now** (cancellations
   appear here as soon as they happen) and clicks **Offer** on one: that is the staff approval.
   The patient is notified; the offer holds for `WAITLIST_OFFER_HOURS`.
3. The patient **accepts** (an explicit button press): the booking goes through
   `BookingService.book` like any other, so every rule (24 h window, minors, red flags, approval
   policy) still applies. If the time was taken meanwhile, the offer fails cleanly and the entry
   goes back to waiting.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from netracare.config import Settings
from netracare.db.models import Doctor, Slot, WaitlistEntry
from netracare.domain.actor import CurrentUser
from netracare.domain.clock import Clock
from netracare.domain.enums import AppointmentType, SlotStatus, WaitlistStatus
from netracare.errors import AppError, ConflictError, NotFoundError, ValidationAppError
from netracare.services.access import AccessPolicy
from netracare.services.audit_service import AuditService
from netracare.services.availability_service import AvailabilityService, AvailableOption
from netracare.services.booking_service import BookCommand, BookingService
from netracare.services.notification_service import NotificationService

OFFER_HOURS = 2


@dataclass(frozen=True)
class JoinCommand:
    patient_id: str
    from_date: date
    to_date: date
    appt_type: AppointmentType = AppointmentType.ROUTINE
    doctor_id: str | None = None
    specialty_code: str | None = None


class WaitlistService:
    def __init__(self, session: Session, clock: Clock, settings: Settings) -> None:
        self.s = session
        self.clock = clock
        self.settings = settings
        self.access = AccessPolicy(session)
        self.audit = AuditService(session)

    # -- patients ---------------------------------------------------------------------------

    def join(self, actor: CurrentUser, cmd: JoinCommand) -> WaitlistEntry:
        self.access.assert_can_act_for_patient(actor, cmd.patient_id)
        doctor_id = (cmd.doctor_id or "").strip() or None  # blank = any doctor of the specialty
        specialty = (cmd.specialty_code or "").strip().upper() or None
        if not doctor_id and not specialty:
            raise ValidationAppError(
                "doctor_or_specialty_required", "choose a doctor or a specialty"
            )
        today = self.clock.now_utc().astimezone(self.settings.tz).date()
        if cmd.to_date < cmd.from_date or cmd.from_date < today:
            raise ValidationAppError("invalid_dates", "choose a date range from today onwards")
        if (cmd.to_date - cmd.from_date).days > 60:
            raise ValidationAppError("range_too_long", "the range can be at most 60 days")
        if doctor_id and self.s.get(Doctor, doctor_id) is None:
            raise NotFoundError("doctor_not_found", "doctor not found")
        entry = WaitlistEntry(
            patient_id=cmd.patient_id,
            doctor_id=doctor_id,
            specialty_code=None if doctor_id else specialty,
            from_date=cmd.from_date,
            to_date=cmd.to_date,
            appt_type=cmd.appt_type,
        )
        self.s.add(entry)
        self.s.flush()
        self.audit.record(actor, "waitlist.join", "waitlist_entry", entry.id)
        return entry

    def mine(self, actor: CurrentUser) -> list[WaitlistEntry]:
        self._expire_offers()
        ids = self.access.patient_ids_for(actor)
        return list(
            self.s.scalars(
                select(WaitlistEntry)
                .where(
                    WaitlistEntry.patient_id.in_(ids or {""}),
                    WaitlistEntry.status.in_((WaitlistStatus.WAITING, WaitlistStatus.OFFERED)),
                )
                .order_by(WaitlistEntry.created_at)
            )
        )

    def _own(self, actor: CurrentUser, entry_id: str) -> WaitlistEntry:
        e = self.s.get(WaitlistEntry, entry_id)
        if e is None or e.patient_id not in self.access.patient_ids_for(actor):
            raise NotFoundError("waitlist_not_found", "waitlist entry not found")
        return e

    def leave(self, actor: CurrentUser, entry_id: str) -> WaitlistEntry:
        e = self._own(actor, entry_id)
        e.status = WaitlistStatus.CANCELLED
        self.audit.record(actor, "waitlist.leave", "waitlist_entry", e.id)
        return e

    def accept(self, actor: CurrentUser, entry_id: str) -> WaitlistEntry:
        """The patient's explicit yes to an offer: book through the normal booking rules."""
        e = self._own(actor, entry_id)
        if e.status is not WaitlistStatus.OFFERED or not e.offered_slot_ids:
            raise ConflictError("no_offer", "there is no open offer for this entry")
        if e.offer_expires_at is None or self.clock.now_utc() >= e.offer_expires_at:
            self._back_to_waiting(e)
            raise ConflictError(
                "offer_expired",
                "this offer has expired; the front desk can offer another time",
                commit=True,  # keep the entry back in line
            )
        first = self.s.get(Slot, e.offered_slot_ids[0])
        if first is None:  # pragma: no cover - slot ids come from availability
            raise NotFoundError("slot_not_found", "slot not found")
        try:
            res = BookingService(self.s, self.clock, self.settings, None).book(
                actor,
                BookCommand(
                    patient_id=e.patient_id,
                    doctor_id=first.doctor_id,
                    slot_ids=tuple(e.offered_slot_ids),
                    type=e.appt_type,
                    reason="from the waitlist",
                    idempotency_key=f"waitlist:{e.id}",
                ),
            )
        except AppError as exc:
            self._back_to_waiting(e)  # e.g. the time was taken meanwhile: keep the place in line
            raise ConflictError(
                "offer_unavailable",
                f"that time can't be booked any more ({exc.code}); you are still on the waitlist",
                commit=True,
            ) from exc
        e.status = WaitlistStatus.BOOKED
        e.appointment_id = res.appointment.id
        self.audit.record(
            actor,
            "waitlist.accept",
            "waitlist_entry",
            e.id,
            after={"appointment_id": res.appointment.id},
        )
        return e

    # -- front desk ---------------------------------------------------------------------------

    def queue(self, limit: int = 100) -> list[tuple[WaitlistEntry, list[AvailableOption]]]:
        """Waiting/offered entries (oldest first) with the free times that match them now."""
        self._expire_offers()
        now = self.clock.now_utc()
        avail = AvailabilityService(self.s, self.settings.tz)
        out = []
        for e in self.s.scalars(
            select(WaitlistEntry)
            .where(WaitlistEntry.status.in_((WaitlistStatus.WAITING, WaitlistStatus.OFFERED)))
            .order_by(WaitlistEntry.created_at)
            .limit(limit)
        ):
            opts = avail.find(
                doctor_id=e.doctor_id,
                specialty_code=e.specialty_code,
                from_date=e.from_date,
                to_date=e.to_date,
                appt_type=e.appt_type,
                now=now,
            )
            out.append((e, opts[:5]))
        return out

    def offer(self, staff: CurrentUser, entry_id: str, slot_ids: list[str]) -> WaitlistEntry:
        e = self.s.get(WaitlistEntry, entry_id)
        if e is None or e.status not in (WaitlistStatus.WAITING, WaitlistStatus.OFFERED):
            raise NotFoundError("waitlist_not_found", "no waiting entry with that id")
        slots = [self.s.get(Slot, sid) for sid in slot_ids]
        if not slots or any(x is None or x.status is not SlotStatus.OPEN for x in slots):
            raise ConflictError("slot_unavailable", "that time is no longer free")
        e.status = WaitlistStatus.OFFERED
        e.offered_slot_ids = list(slot_ids)
        e.offered_by = staff.id
        e.offer_expires_at = self.clock.now_utc() + timedelta(hours=OFFER_HOURS)
        first = slots[0]
        if first is None:  # pragma: no cover - checked above
            raise ConflictError("slot_unavailable", "that time is no longer free")
        doctor = self.s.get(Doctor, first.doctor_id)
        NotificationService(self.s, self.settings.tz).enqueue(
            e.patient_id,
            "waitlist_offer",
            {
                "doctor": doctor.full_name if doctor else "a doctor",
                "when": first.start_utc.astimezone(self.settings.tz).strftime("%a %d %b, %I:%M %p"),
                "hours": OFFER_HOURS,
            },
        )
        self.audit.record(
            staff, "waitlist.offer", "waitlist_entry", e.id, after={"slot_ids": list(slot_ids)}
        )
        return e

    def _back_to_waiting(self, e: WaitlistEntry) -> None:
        e.status = WaitlistStatus.WAITING
        e.offered_slot_ids = []
        e.offer_expires_at = None

    def _expire_offers(self) -> None:
        now = self.clock.now_utc()
        for e in self.s.scalars(
            select(WaitlistEntry).where(
                WaitlistEntry.status == WaitlistStatus.OFFERED,
                WaitlistEntry.offer_expires_at <= now,
            )
        ):
            self._back_to_waiting(e)
