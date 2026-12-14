"""Clinic-side lab orders (Phase 6): which orders a caller may see, their status (refreshed from
the partner lab), sample pickups, and the report-ready sync.

The partner lab is reached through `LabPort` (the MCP client in production, a fake in tests).
Its payloads are untrusted: `LabStatusView.from_lab` keeps only whitelisted fields (status and
three timestamps) and drops everything else, including the lab's free-text notes. Nothing here
stores, returns or interprets a result value.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session

from netracare.config import Settings
from netracare.db.models import Doctor, LabOrder, LabSyncState
from netracare.domain.actor import CurrentUser
from netracare.domain.clock import Clock
from netracare.domain.enums import LabOrderStatus, Role
from netracare.errors import NotFoundError
from netracare.labs import templates
from netracare.log import get_logger
from netracare.services.access import AccessPolicy
from netracare.services.audit_service import AuditService
from netracare.services.notification_service import NotificationService

log = get_logger(__name__)


class LabUnavailable(Exception):  # noqa: N818 - an expected outage, like LLMUnavailable
    """The partner lab could not be reached (or refused for a reason the patient can't fix)."""

    def __init__(self, code: str = "lab_unavailable") -> None:
        super().__init__(code)
        self.code = code


class LabRejected(Exception):  # noqa: N818 - the lab said no (e.g. window gone)
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class LabPort(Protocol):
    """The partner lab, as the clinic uses it (least privilege: no result values)."""

    def get_order_status(self, order_ref: str) -> dict[str, Any]: ...
    def list_pickup_windows(self, order_ref: str) -> list[str]: ...
    def schedule_sample_pickup(self, order_ref: str, window_start: str) -> dict[str, Any]: ...
    def list_report_events(self, after_id: int) -> list[dict[str, Any]]: ...


def _ts(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def map_status(raw: Any) -> LabOrderStatus:
    try:
        return LabOrderStatus(str(raw))
    except ValueError:
        log.warning("labs.unknown_status")  # the value itself is not logged
        return LabOrderStatus.PROCESSING


@dataclass(frozen=True)
class LabStatusView:
    """The only shape lab data takes inside the clinic."""

    status: LabOrderStatus
    ready_at: datetime | None = None
    pickup_window_start: datetime | None = None

    @classmethod
    def from_lab(cls, payload: dict[str, Any]) -> LabStatusView:
        return cls(
            status=map_status(payload.get("status")),
            ready_at=_ts(payload.get("ready_at")),
            pickup_window_start=_ts(payload.get("pickup_window_start")),
        )


@dataclass(frozen=True)
class OrderView:
    order_id: str
    lab_order_ref: str
    patient_id: str
    test_name: str
    doctor_name: str
    status: LabOrderStatus
    ordered_at: datetime
    ready_at: datetime | None
    pickup_window_start: datetime | None
    stale: bool = False  # the lab could not be reached: last known status


class LabService:
    def __init__(
        self, session: Session, clock: Clock, settings: Settings, lab: LabPort | None
    ) -> None:
        self.s = session
        self.clock = clock
        self.settings = settings
        self.lab = lab
        self.access = AccessPolicy(session)

    # -- who sees what ------------------------------------------------------------------------

    def _visible(self, actor: CurrentUser) -> Any:
        stmt = select(LabOrder).order_by(LabOrder.ordered_at.desc())
        if actor.role is Role.PATIENT:
            return stmt.where(LabOrder.patient_id.in_(self.access.patient_ids_for(actor) or {""}))
        if actor.role is Role.DOCTOR:
            return stmt.where(LabOrder.doctor_id == (actor.doctor_id or ""))
        if actor.is_staff:  # front desk and admins (statuses only; MCP grants admins none)
            return stmt
        return stmt.where(LabOrder.id == "")

    def orders_for(self, actor: CurrentUser, *, limit: int = 50) -> list[OrderView]:
        return [self._view(o) for o in self.s.scalars(self._visible(actor).limit(limit))]

    def get(self, actor: CurrentUser, order_id: str) -> LabOrder:
        order: LabOrder | None = self.s.scalar(self._visible(actor).where(LabOrder.id == order_id))
        if order is None:
            raise NotFoundError("lab_order_not_found", "lab order not found")
        return order

    def ready_for_review(self, actor: CurrentUser) -> list[OrderView]:
        """A doctor's worklist: their patients' reports that are ready."""
        stmt = self._visible(actor).where(LabOrder.status == LabOrderStatus.REPORT_READY)
        return [self._view(o) for o in self.s.scalars(stmt.limit(50))]

    # -- status, pickups ----------------------------------------------------------------------

    def status(self, actor: CurrentUser, order_id: str) -> OrderView:
        """The order's status, refreshed from the lab when it can be reached."""
        order = self.get(actor, order_id)
        if self.lab is None:
            return self._view(order, stale=True)
        try:
            view = LabStatusView.from_lab(self.lab.get_order_status(order.lab_order_ref))
        except LabUnavailable:
            return self._view(order, stale=True)
        self._apply(order, view)
        return self._view(order)

    def pickup_windows(self, actor: CurrentUser, order_id: str) -> list[datetime]:
        order = self.get(actor, order_id)
        if self.lab is None:
            raise LabUnavailable()
        windows = [_ts(w) for w in self.lab.list_pickup_windows(order.lab_order_ref)]
        return [w for w in windows if w is not None]

    def schedule_pickup(self, actor: CurrentUser, order_id: str, window: datetime) -> OrderView:
        order = self.get(actor, order_id)
        if actor.role is Role.DOCTOR:
            raise NotFoundError("lab_order_not_found", "lab order not found")
        if self.lab is None:
            raise LabUnavailable()
        payload = self.lab.schedule_sample_pickup(order.lab_order_ref, window.isoformat())
        self._apply(order, LabStatusView.from_lab(payload))
        AuditService(self.s).record(
            actor,
            "lab.pickup_scheduled",
            "lab_order",
            order.id,
            after={"window": window.isoformat()},
        )
        NotificationService(self.s, self.settings.tz).enqueue(
            order.patient_id,
            templates.NOTIFY_PICKUP_SCHEDULED,
            {"test": order.test_name, "when": self._local(window)},
        )
        return self._view(order)

    # -- sync ---------------------------------------------------------------------------------

    def sync(self) -> dict[str, int]:
        """Apply partner-lab events after the cursor. A report becoming ready notifies the
        patient once (the doctor sees it on their worklist). Idempotent."""
        if self.lab is None:
            raise LabUnavailable()
        state = self.s.get(LabSyncState, 1) or LabSyncState(id=1, last_event_id=0)
        self.s.add(state)
        events = self.lab.list_report_events(state.last_event_id)
        updated = notified = 0
        for e in events:
            state.last_event_id = max(state.last_event_id, int(e.get("event_id", 0)))
            order = self.s.scalar(
                select(LabOrder).where(LabOrder.lab_order_ref == str(e.get("order_ref")))
            )
            if order is None:  # an order the clinic doesn't know: ignore
                continue
            view = LabStatusView(
                status=map_status(e.get("status")),
                ready_at=_ts(e.get("at")) if e.get("kind") == "report_ready" else None,
            )
            self._apply(order, view)
            updated += 1
            if order.status is LabOrderStatus.REPORT_READY and order.patient_notified_at is None:
                NotificationService(self.s, self.settings.tz).enqueue(
                    order.patient_id,
                    templates.NOTIFY_REPORT_READY,
                    {"test": order.test_name, "doctor": self._doctor_name(order.doctor_id)},
                )
                order.patient_notified_at = self.clock.now_utc()
                notified += 1
        state.synced_at = self.clock.now_utc()
        self.s.flush()
        return {"events": len(events), "updated": updated, "notified": notified}

    # -- helpers ------------------------------------------------------------------------------

    def _apply(self, order: LabOrder, view: LabStatusView) -> None:
        order.status = view.status
        if view.ready_at is not None:
            order.ready_at = view.ready_at
        if view.pickup_window_start is not None:
            order.pickup_window_start = view.pickup_window_start
        order.last_synced_at = self.clock.now_utc()

    def _doctor_name(self, doctor_id: str) -> str:
        return (
            self.s.scalar(select(Doctor.full_name).where(Doctor.id == doctor_id)) or "your doctor"
        )

    def _local(self, dt: datetime) -> str:
        return dt.astimezone(self.settings.tz).strftime("%a %d %b, %H:%M")

    def _view(self, o: LabOrder, *, stale: bool = False) -> OrderView:
        return OrderView(
            order_id=o.id,
            lab_order_ref=o.lab_order_ref,
            patient_id=o.patient_id,
            test_name=o.test_name,
            doctor_name=self._doctor_name(o.doctor_id),
            status=o.status,
            ordered_at=o.ordered_at,
            ready_at=o.ready_at,
            pickup_window_start=o.pickup_window_start,
            stale=stale,
        )

    def reply(self, view: OrderView) -> str:
        """The patient-facing status sentence (a template; never the lab's words)."""
        pickup = self._local(view.pickup_window_start) if view.pickup_window_start else ""
        text = templates.status_reply(
            view.status, test=view.test_name, doctor=view.doctor_name, pickup=pickup
        )
        return text + (templates.STALE_SUFFIX if view.stale else "")
