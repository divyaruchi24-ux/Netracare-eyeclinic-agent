"""Appointment reminders with pre-visit preparation (Phase 7, improvement #6).

`python -m netracare.services.reminders run` (on a schedule, e.g. every 15 minutes). For each
**confirmed** appointment it sends, through the notification outbox, at most once each:

* `reminder_week`, about 7 days before, only when the visit needs early preparation (the
  contact-lens pause before refractive or cataract evaluations takes 1-3 weeks);
* `reminder_day`, within 24 hours;
* `reminder_hours`, within 2 hours.

Preparation lines are clinic-approved text from the KB prep documents (dilation, contact-lens
pause), chosen by visit type and specialty: deterministic, no LLM, never medical advice.
Idempotent: a reminder already in the outbox for that appointment is never sent again.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from netracare.config import Settings
from netracare.db.models import Appointment, Doctor, NotificationOutbox, Specialty
from netracare.domain.clock import Clock
from netracare.domain.enums import AppointmentStatus, AppointmentType
from netracare.services.notification_service import NotificationService

DILATION = (
    "Your visit may include dilating eye drops: arrange a driver or taxi (do not drive for "
    "4-6 hours afterwards), bring sunglasses, and allow 2-3 hours."
)
LENS_PAUSE = (
    "If you wear contact lenses, stop wearing them before this visit: soft lenses 1 week, toric "
    "soft lenses 2 weeks, rigid (RGP) lenses 3 weeks. Wear your glasses instead."
)
BRING = (
    "Bring your current glasses, a list of the medicines and eye drops you use, and previous "
    "eye reports."
)

KINDS = ("reminder_week", "reminder_day", "reminder_hours")


@dataclass(frozen=True)
class Window:
    kind: str
    lead: timedelta  # send when the visit is at most this far away
    floor: timedelta  # ... and more than this far away


WINDOWS = (
    Window("reminder_week", timedelta(days=7), timedelta(days=6)),
    Window("reminder_day", timedelta(hours=24), timedelta(hours=2)),
    Window("reminder_hours", timedelta(hours=2), timedelta(0)),
)


def prep_lines(appt_type: AppointmentType, specialty: str | None) -> list[str]:
    lines = []
    if appt_type is AppointmentType.NEW_PATIENT or specialty in ("RETINA", "GLAUCOMA"):
        lines.append(DILATION)
    if appt_type is AppointmentType.SURGERY_CONSULT or specialty == "CORNEA":
        lines.append(LENS_PAUSE)
    lines.append(BRING)
    return lines


class ReminderService:
    def __init__(self, session: Session, clock: Clock, settings: Settings) -> None:
        self.s = session
        self.clock = clock
        self.settings = settings
        self.notify = NotificationService(session, settings.tz)

    def _specialty(self, doctor_id: str) -> str | None:
        return self.s.scalar(
            select(Specialty.code)
            .join(Doctor, Doctor.specialty_id == Specialty.id)
            .where(Doctor.id == doctor_id)
        )

    def _sent(self, appts: list[Appointment]) -> set[tuple[str, str]]:
        patients = {a.patient_id for a in appts}
        rows = self.s.scalars(
            select(NotificationOutbox).where(
                NotificationOutbox.to_patient_id.in_(patients),
                NotificationOutbox.template.in_(KINDS),
            )
        )
        return {(str((r.payload_json or {}).get("appointment_id")), r.template) for r in rows}

    def run(self) -> dict[str, int]:
        now = self.clock.now_utc()
        appts = list(
            self.s.scalars(
                select(Appointment).where(
                    Appointment.status == AppointmentStatus.CONFIRMED,
                    Appointment.start_utc > now,
                    Appointment.start_utc <= now + timedelta(days=7),
                )
            )
        )
        sent = self._sent(appts)
        counts = dict.fromkeys(KINDS, 0)
        for a in appts:
            until = a.start_utc - now
            specialty = self._specialty(a.doctor_id)
            prep = prep_lines(a.type, specialty)
            for w in WINDOWS:
                if not (w.floor < until <= w.lead) or (a.id, w.kind) in sent:
                    continue
                if w.kind == "reminder_week" and LENS_PAUSE not in prep:
                    continue  # the week-ahead reminder is only for early preparation
                lines = [LENS_PAUSE] if w.kind == "reminder_week" else prep
                self.notify.for_appointment(a, w.kind, prep=" ".join(lines))
                sent.add((a.id, w.kind))
                counts[w.kind] += 1
        self.s.flush()
        return counts


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - thin CLI wrapper
    from netracare.config import get_settings
    from netracare.db.session import begin_write, make_engine, make_session_factory
    from netracare.domain.clock import SystemClock

    args = argv if argv is not None else sys.argv[1:]
    if args[:1] != ["run"]:
        print("usage: python -m netracare.services.reminders run")
        return 2
    settings = get_settings()
    with make_session_factory(make_engine(settings.database_url))() as s:
        begin_write(s)
        counts = ReminderService(s, SystemClock(), settings).run()
        s.commit()
    print("reminders sent:", counts)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
