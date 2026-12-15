"""Cost estimates (Phase 7, improvement #10), from the clinic's **current** price list and
insurer list in the knowledge base. The superseded price list is never used. Coverage wording
follows the insurance document ("commonly covered when medically necessary", "usually not
covered") and is never a promise: the insurer decides. Every estimate carries that disclaimer.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from netracare.db.models import KbChunk
from netracare.errors import NotFoundError, ValidationAppError

PRICE_SLUG = "price-list"
INSURANCE_SLUG = "accepted-insurance"
DISCLAIMER = (
    "Estimate only. The final cost depends on the doctor's assessment and any tests advised, "
    "and is confirmed by the front desk. Insurance coverage is decided by your insurer under "
    "your policy, not by the clinic."
)
_ROW = re.compile(r"^\|\s*([^|]+?)\s*\|\s*([^|]+?)\s*\|(?:\s*([^|]+?)\s*\|)?\s*$")
_NOT_COVERED = re.compile(r"\b(?:lasik|smile|prk|refractive)\b", re.IGNORECASE)
_MEDICAL = re.compile(
    r"\b(?:cataract|glaucoma|diabetic|retina|oculoplasty|squint|dry eye)\b", re.IGNORECASE
)


@dataclass(frozen=True)
class PriceItem:
    service: str
    price_inr: int
    per_eye: bool


@dataclass(frozen=True)
class Insurer:
    name: str
    cashless: bool
    reimbursement: bool


@dataclass(frozen=True)
class Estimate:
    service: str
    unit_price_inr: int
    eyes: int
    total_inr: int
    insurer: str | None
    cashless: bool | None
    coverage_note: str
    source: str
    effective_date: date
    disclaimer: str = DISCLAIMER
    notes: list[str] = field(default_factory=list)


def _current_text(s: Session, slug: str) -> tuple[str, int, date]:
    rows = list(
        s.scalars(
            select(KbChunk)
            .where(KbChunk.slug == slug, KbChunk.is_current)
            .order_by(KbChunk.ordinal)
        )
    )
    if not rows:
        raise NotFoundError("estimate_unavailable", f"no current {slug} in the knowledge base")
    return "\n".join(r.text for r in rows), rows[0].version, rows[0].effective_date


def _table(text: str) -> list[list[str]]:
    out = []
    for line in text.splitlines():
        m = _ROW.match(line.strip())
        if m and not set(m.group(1)) <= {"-", ":", " "}:
            out.append([g for g in m.groups() if g is not None])
    return out[1:] if out else []  # drop the header row


class EstimateService:
    def __init__(self, session: Session) -> None:
        self.s = session

    def catalog(self) -> tuple[list[PriceItem], str, date]:
        text, version, effective = _current_text(self.s, PRICE_SLUG)
        items = []
        for cells in _table(text):
            digits = re.sub(r"[^\d]", "", cells[1])
            if digits:
                name = cells[0]
                items.append(PriceItem(name, int(digits), "per eye" in name.lower()))
        return items, f"{PRICE_SLUG} v{version}", effective

    def insurers(self) -> list[Insurer]:
        text, _, _ = _current_text(self.s, INSURANCE_SLUG)
        return [
            Insurer(c[0], c[1].lower().startswith("yes"), c[2].lower().startswith("yes"))
            for c in _table(text)
            if len(c) == 3
        ]

    def estimate(self, service: str, insurer: str | None = None, eyes: int = 1) -> Estimate:
        items, source, effective = self.catalog()
        item = next((i for i in items if i.service.lower() == service.strip().lower()), None)
        if item is None:
            raise NotFoundError("service_not_found", "that service is not on the price list")
        if eyes not in (1, 2):
            raise ValidationAppError("invalid_eyes", "eyes must be 1 or 2")
        count = eyes if item.per_eye else 1
        notes = []
        if not item.per_eye and eyes == 2:
            notes.append("This price already covers both eyes or the whole visit.")
        ins = None
        if insurer:
            ins = next(
                (i for i in self.insurers() if i.name.lower() == insurer.strip().lower()), None
            )
            if ins is None:
                raise NotFoundError("insurer_not_found", "that insurer is not on our accepted list")
        if _NOT_COVERED.search(item.service):
            coverage = (
                "Usually not covered by insurance (refractive surgery for spectacle independence)."
            )
        elif _MEDICAL.search(item.service):
            coverage = "Commonly covered when medically necessary, subject to your policy terms."
        else:
            coverage = "Depends on your policy; please check with your insurer."
        return Estimate(
            service=item.service,
            unit_price_inr=item.price_inr,
            eyes=count,
            total_inr=item.price_inr * count,
            insurer=ins.name if ins else None,
            cashless=ins.cashless if ins else None,
            coverage_note=coverage,
            source=source,
            effective_date=effective,
            notes=notes,
        )
