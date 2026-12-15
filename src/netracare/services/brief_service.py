"""Doctor handoff briefs (Phase 7, improvement #8).

Before each visit, a structured summary for the treating doctor, assembled from the record
with no LLM:

* the **patient-reported** reason for the visit (labelled as such, never rewritten);
* red-flag history: levels, policy codes and dates (no free text beyond the reason);
* prior visits (date, doctor, type, status) and the no-show count;
* partner-lab orders (test name + status only; never results);
* why the booking needed front-desk approval, if it did.

A doctor sees briefs for **their own** appointments only.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from netracare.config import Settings
from netracare.db.models import Appointment, Doctor, LabOrder, Patient, TriageAlert
from netracare.domain.actor import CurrentUser
from netracare.domain.enums import AppointmentStatus, Role
from netracare.domain.policies import is_minor
from netracare.errors import ForbiddenError

UPCOMING = (
    AppointmentStatus.REQUESTED,
    AppointmentStatus.PENDING_APPROVAL,
    AppointmentStatus.CONFIRMED,
    AppointmentStatus.CHECKED_IN,
)
PAST = (AppointmentStatus.COMPLETED, AppointmentStatus.NO_SHOW, AppointmentStatus.CANCELLED)
REPORTED_LABEL = "Patient-reported (not verified by a clinician)"


@dataclass
class Brief:
    appointment_id: str
    start_local: str
    appt_type: str
    status: str
    patient_id: str
    patient_name: str
    age: int
    is_minor: bool
    reason: str | None
    reason_label: str = REPORTED_LABEL
    approval_reasons: list[str] = field(default_factory=list)
    red_flags: list[dict[str, Any]] = field(default_factory=list)
    prior_visits: list[dict[str, Any]] = field(default_factory=list)
    no_show_count: int = 0
    lab_orders: list[dict[str, Any]] = field(default_factory=list)


class BriefService:
    def __init__(self, session: Session, settings: Settings) -> None:
        self.s = session
        self.settings = settings

    def for_day(self, actor: CurrentUser, day: date) -> list[Brief]:
        if actor.role is not Role.DOCTOR or not actor.doctor_id:
            raise ForbiddenError("forbidden", "briefs are for doctors")
        tz = self.settings.tz
        start = datetime.combine(day, datetime.min.time(), tz)
        appts = self.s.scalars(
            select(Appointment)
            .where(
                Appointment.doctor_id == actor.doctor_id,
                Appointment.status.in_(UPCOMING),
                Appointment.start_utc >= start,
                Appointment.start_utc < start + timedelta(days=1),
            )
            .order_by(Appointment.start_utc)
        )
        return [self._brief(a, day) for a in appts]

    def _brief(self, a: Appointment, day: date) -> Brief:
        tz = self.settings.tz
        p = self.s.get(Patient, a.patient_id)
        if p is None:  # pragma: no cover - FK guarantees it
            raise LookupError(a.patient_id)
        age = day.year - p.dob.year - ((day.month, day.day) < (p.dob.month, p.dob.day))
        alerts = self.s.scalars(
            select(TriageAlert)
            .where(
                TriageAlert.patient_id == p.id,
                TriageAlert.created_at >= a.start_utc - timedelta(days=180),
            )
            .order_by(TriageAlert.created_at.desc())
            .limit(5)
        )
        prior = self.s.scalars(
            select(Appointment)
            .where(
                Appointment.patient_id == p.id,
                Appointment.start_utc < a.start_utc,
                Appointment.status.in_(PAST),
            )
            .order_by(Appointment.start_utc.desc())
            .limit(5)
        )
        doctors = {d.id: d.full_name for d in self.s.scalars(select(Doctor))}
        labs = self.s.scalars(
            select(LabOrder).where(LabOrder.patient_id == p.id).order_by(LabOrder.ordered_at.desc())
        )
        return Brief(
            appointment_id=a.id,
            start_local=a.start_utc.astimezone(tz).isoformat(),
            appt_type=a.type.value,
            status=a.status.value,
            patient_id=p.id,
            patient_name=p.full_name,
            age=age,
            is_minor=is_minor(p.dob, day),
            reason=a.reason_text,
            approval_reasons=list(a.approval_reasons or []),
            red_flags=[
                {
                    "level": t.level.value,
                    "codes": list(t.codes),
                    "date": t.created_at.astimezone(tz).date().isoformat(),
                }
                for t in alerts
            ],
            prior_visits=[
                {
                    "date": v.start_utc.astimezone(tz).date().isoformat(),
                    "doctor": doctors.get(v.doctor_id, "a doctor"),
                    "type": v.type.value,
                    "status": v.status.value,
                }
                for v in prior
            ],
            no_show_count=p.no_show_count,
            lab_orders=[{"test": o.test_name, "status": o.status.value} for o in labs],
        )
