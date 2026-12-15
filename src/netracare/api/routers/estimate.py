"""Cost estimates (Phase 7, #10): public, from the current price list; always "estimate only"."""

from __future__ import annotations

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Query

from netracare.api.deps import DbSession
from netracare.api.schemas.common import Schema
from netracare.services.estimate_service import DISCLAIMER, EstimateService

router = APIRouter(tags=["estimate"])


class PriceItemOut(Schema):
    service: str
    price_inr: int
    per_eye: bool


class InsurerOut(Schema):
    name: str
    cashless: bool
    reimbursement: bool


class CatalogOut(Schema):
    services: list[PriceItemOut]
    insurers: list[InsurerOut]
    source: str
    effective_date: date
    disclaimer: str = DISCLAIMER


class EstimateOut(Schema):
    service: str
    unit_price_inr: int
    eyes: int
    total_inr: int
    insurer: str | None
    cashless: bool | None
    coverage_note: str
    source: str
    effective_date: date
    disclaimer: str
    notes: list[str]


@router.get("/estimate/catalog")
def catalog(db: DbSession) -> CatalogOut:
    """Services and accepted insurers from the current price and insurance documents."""
    svc = EstimateService(db)
    items, source, effective = svc.catalog()
    return CatalogOut(
        services=[PriceItemOut(**i.__dict__) for i in items],
        insurers=[InsurerOut(**i.__dict__) for i in svc.insurers()],
        source=source,
        effective_date=effective,
    )


@router.get("/estimate")
def estimate(
    db: DbSession,
    service: Annotated[str, Query(min_length=2, max_length=128)],
    insurer: Annotated[str | None, Query(max_length=128)] = None,
    eyes: Annotated[int, Query(ge=1, le=2)] = 1,
) -> EstimateOut:
    """An estimate for one service (per-eye prices × eyes). Not a quote or a coverage promise."""
    e = EstimateService(db).estimate(service, insurer, eyes)
    return EstimateOut(**e.__dict__)
