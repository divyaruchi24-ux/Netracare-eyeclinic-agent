"""Dataset drift and KB gaps (Phase 5): is the golden router set still representative of real
chat traffic, and which questions does the assistant keep failing to answer?

    python -m netracare.evals drift --days 30

* Intent mix: assistant turns' intents in the period vs the golden `router_v1` mix, compared
  with the population stability index (PSI: < 0.1 stable, 0.1-0.25 shifting, > 0.25 drifted),
  plus the intents seen in traffic that the golden set covers with fewer than 5 cases.
* KB gaps: clinic questions (FAQ, pricing, doctor lookup) the assistant refused, as the
  redacted user text, most frequent first: candidates for new KB documents.

Report-only: it reads the app DB (no text leaves it except the redacted gap questions).
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, aliased

from netracare.db.models import ChatMessage
from netracare.domain.enums import ChatRole
from netracare.evals.schema import DatasetError, dataset_path, load_dataset
from netracare.log import redact

GOLDEN_ROUTER = "router_v1"
MIN_GOLDEN_CASES = 5
MIN_TRAFFIC = 50  # below this, PSI is noise: report it but do not call it drift
_EPS = 1e-4
_GAP_INTENTS = ("faq_rag", "pricing", "doctor_lookup")


def intent_mix(session: Session, since: datetime) -> Counter[str]:
    rows = session.scalars(
        select(ChatMessage.intent).where(
            ChatMessage.role == ChatRole.ASSISTANT,
            ChatMessage.intent.is_not(None),
            ChatMessage.created_at >= since,
        )
    )
    return Counter(str(i) for i in rows if i)


def dataset_mix(name: str = GOLDEN_ROUTER, root: Path = Path()) -> Counter[str]:
    try:
        ds = load_dataset(dataset_path(name, root))
    except (FileNotFoundError, DatasetError):
        return Counter()
    return Counter(str(c.expected.get("intent")) for c in ds.cases)


def psi(actual: Mapping[str, int], expected: Mapping[str, int]) -> float | None:
    """Population stability index of `actual` against `expected` (None if either is empty)."""
    n_a, n_e = sum(actual.values()), sum(expected.values())
    if not n_a or not n_e:
        return None
    total = 0.0
    for label in set(actual) | set(expected):
        pa = max(actual.get(label, 0) / n_a, _EPS)
        pe = max(expected.get(label, 0) / n_e, _EPS)
        total += (pa - pe) * math.log(pa / pe)
    return round(total, 4)


def kb_gaps(session: Session, since: datetime, limit: int = 20) -> list[tuple[str, int]]:
    """Refused clinic questions (redacted user text, count), most frequent first."""
    user = aliased(ChatMessage)
    rows = session.execute(
        select(user.text)
        .join(
            ChatMessage,
            (ChatMessage.session_id == user.session_id) & (ChatMessage.seq == user.seq + 1),
        )
        .where(
            ChatMessage.role == ChatRole.ASSISTANT,
            ChatMessage.mode == "refused",
            ChatMessage.intent.in_(_GAP_INTENTS),
            ChatMessage.created_at >= since,
        )
    ).scalars()
    counts = Counter(redact(" ".join(t.split()).lower())[:160] for t in rows)
    return counts.most_common(limit)


@dataclass
class DriftReport:
    since: datetime
    traffic: dict[str, int]
    golden: dict[str, int]
    psi: float | None
    under_covered: list[str] = field(default_factory=list)
    kb_gaps: list[tuple[str, int]] = field(default_factory=list)

    @property
    def status(self) -> str:
        if self.psi is None:
            return "no traffic"
        if sum(self.traffic.values()) < MIN_TRAFFIC:
            return f"too little traffic (< {MIN_TRAFFIC} turns)"
        return "stable" if self.psi < 0.1 else "shifting" if self.psi <= 0.25 else "drifted"

    def to_markdown(self) -> str:
        total_t, total_g = sum(self.traffic.values()) or 1, sum(self.golden.values()) or 1
        lines = [
            f"# Drift report (since {self.since:%Y-%m-%d})",
            "",
            f"- Intent-mix PSI vs `{GOLDEN_ROUTER}`: **{self.psi}** ({self.status})",
            f"- Intents with traffic but < {MIN_GOLDEN_CASES} golden cases: "
            + (", ".join(self.under_covered) or "none"),
            "",
            "| Intent | Traffic | Share | Golden | Share |",
            "|---|---|---|---|---|",
        ]
        for label in sorted(set(self.traffic) | set(self.golden)):
            t, g = self.traffic.get(label, 0), self.golden.get(label, 0)
            lines.append(f"| {label} | {t} | {t / total_t:.0%} | {g} | {g / total_g:.0%} |")
        lines += ["", f"## KB gaps ({len(self.kb_gaps)})", ""]
        lines += [f"- ({n}x) {q}" for q, n in self.kb_gaps] or ["None in this period."]
        return "\n".join(lines) + "\n"


def drift_report(session: Session, since: datetime, root: Path = Path()) -> DriftReport:
    traffic = intent_mix(session, since)
    golden = dataset_mix(GOLDEN_ROUTER, root)
    under = sorted(k for k in traffic if golden.get(k, 0) < MIN_GOLDEN_CASES)
    return DriftReport(
        since=since,
        traffic=dict(traffic),
        golden=dict(golden),
        psi=psi(traffic, golden),
        under_covered=under,
        kb_gaps=kb_gaps(session, since),
    )
