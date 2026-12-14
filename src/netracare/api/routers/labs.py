"""Lab orders (Phase 6): statuses and sample pickups for patients (and guardians), the front
desk's list, and the doctor's "reports ready for review" worklist. Statuses only: the clinic
never holds or shows result values."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Request
from pydantic import Field

from netracare.api.deps import ClockDep, DbSession, SettingsDep
from netracare.api.schemas.common import Schema
from netracare.api.security import (
    DoctorUserDep,
    PatientUserDep,
    StaffUserDep,
)
from netracare.domain.enums import LabOrderStatus
from netracare.errors import ConflictError, ServiceUnavailableError
from netracare.labs.service import LabPort, LabRejected, LabService, LabUnavailable, OrderView

router = APIRouter(tags=["labs"])
OrderId = Annotated[str, Path(max_length=36)]


def get_lab_port(request: Request) -> LabPort | None:
    port: LabPort | None = getattr(request.app.state, "lab_port", None)
    return port


LabPortDep = Annotated[LabPort | None, Depends(get_lab_port)]


class LabOrderOut(Schema):
    order_id: str
    lab_order_ref: str
    patient_id: str
    test_name: str
    doctor_name: str
    status: LabOrderStatus
    ordered_at: datetime
    ready_at: datetime | None
    pickup_window_start: datetime | None
    stale: bool = False
    message: str = ""


class PickupWindowsOut(Schema):
    windows: list[datetime]
    window_hours: int = 2


class PickupIn(Schema):
    window_start: datetime = Field(description="One of the offered windows")


def _out(svc: LabService, v: OrderView) -> LabOrderOut:
    return LabOrderOut(**v.__dict__, message=svc.reply(v))


def _lab_errors(fn: Any) -> Any:
    try:
        return fn()
    except LabUnavailable:
        raise ServiceUnavailableError(
            "lab_unavailable", "the lab can't be reached right now; please try again later"
        ) from None
    except LabRejected as exc:
        raise ConflictError(
            exc.code, "the lab could not do that; please pick another time"
        ) from None


def _svc(db: DbSession, clock: ClockDep, settings: SettingsDep, lab: LabPortDep) -> LabService:
    return LabService(db, clock, settings, lab)


SvcDep = Annotated[LabService, Depends(_svc)]


@router.get("/me/lab-orders")
def my_lab_orders(user: PatientUserDep, svc: SvcDep) -> list[LabOrderOut]:
    """Your (and your dependants') lab tests, with the last known status."""
    return [_out(svc, v) for v in svc.orders_for(user)]


@router.get("/me/lab-orders/{order_id}")
def my_lab_order(user: PatientUserDep, svc: SvcDep, order_id: OrderId) -> LabOrderOut:
    """One lab test, refreshed from the lab when it can be reached."""
    return _out(svc, svc.status(user, order_id))


@router.get("/me/lab-orders/{order_id}/pickup-windows")
def pickup_windows(user: PatientUserDep, svc: SvcDep, order_id: OrderId) -> PickupWindowsOut:
    return PickupWindowsOut(windows=_lab_errors(lambda: svc.pickup_windows(user, order_id)))


@router.post("/me/lab-orders/{order_id}/pickup")
def schedule_pickup(
    user: PatientUserDep, svc: SvcDep, order_id: OrderId, body: PickupIn
) -> LabOrderOut:
    view = _lab_errors(lambda: svc.schedule_pickup(user, order_id, body.window_start))
    return _out(svc, view)


@router.get("/front-desk/lab-orders")
def desk_lab_orders(user: StaffUserDep, svc: SvcDep) -> list[LabOrderOut]:
    return [_out(svc, v) for v in svc.orders_for(user, limit=200)]


@router.get("/doctors/me/lab-reports-ready")
def reports_ready(user: DoctorUserDep, svc: SvcDep) -> list[LabOrderOut]:
    """Your patients' reports that are ready for you to review (in the lab's portal)."""
    return [_out(svc, v) for v in svc.ready_for_review(user)]
