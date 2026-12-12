"""Production AI quality for the admin dashboard (Phase 5): latency, errors, cost per
conversation, the intent mix, safety and handoff counts, drift and KB gaps.

Computed from `llm_calls`, `chat_sessions`, `chat_messages`, `chat_handoffs` and
`triage_alerts`; no prompt or completion text is read (KB-gap questions are redacted).
Eval results themselves live in Opik and the CI artifacts.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from netracare.db.models import ChatHandoff, ChatMessage, ChatSession, LLMCall, TriageAlert
from netracare.domain.clock import Clock
from netracare.domain.enums import ChatRole, LLMCallStatus, RedFlagLevel
from netracare.evals.drift import drift_report
from netracare.evals.stats import percentile


@dataclass
class PurposeStats:
    calls: int
    errors: int
    p50_ms: float
    p95_ms: float

    @property
    def error_rate(self) -> float:
        return round(self.errors / self.calls, 4) if self.calls else 0.0


@dataclass
class AiQuality:
    days: int
    conversations: int
    cost_per_conversation_mean: float
    cost_per_conversation_p95: float
    llm: dict[str, PurposeStats] = field(default_factory=dict)
    intents: dict[str, int] = field(default_factory=dict)
    modes: dict[str, int] = field(default_factory=dict)
    refusals: int = 0
    handoffs: int = 0
    emergencies: int = 0
    urgent: int = 0
    drift_psi: float | None = None
    drift_status: str = "no traffic"
    under_covered: list[str] = field(default_factory=list)
    kb_gaps: list[tuple[str, int]] = field(default_factory=list)


class AiQualityService:
    def __init__(self, session: Session, clock: Clock, root: Path = Path()) -> None:
        self.s = session
        self.clock = clock
        self.root = root

    def summary(self, days: int = 30) -> AiQuality:
        since = self.clock.now_utc() - timedelta(days=days)
        llm = self._llm(since)
        costs = [
            float(c)
            for c in self.s.scalars(
                select(ChatSession.cost_usd).where(
                    ChatSession.created_at >= since, ChatSession.turns > 0
                )
            )
        ]
        modes = Counter(
            str(m)
            for m in self.s.scalars(
                select(ChatMessage.mode).where(
                    ChatMessage.role == ChatRole.ASSISTANT,
                    ChatMessage.created_at >= since,
                    ChatMessage.mode.is_not(None),
                )
            )
        )
        alerts = Counter(
            level
            for level in self.s.scalars(
                select(TriageAlert.level).where(TriageAlert.created_at >= since)
            )
        )
        handoffs = self.s.scalar(
            select(func.count(ChatHandoff.id)).where(ChatHandoff.created_at >= since)
        )
        drift = drift_report(self.s, since, self.root)
        return AiQuality(
            days=days,
            conversations=len(costs),
            cost_per_conversation_mean=round(sum(costs) / len(costs), 6) if costs else 0.0,
            cost_per_conversation_p95=round(percentile(costs, 95), 6) if costs else 0.0,
            llm=llm,
            intents=drift.traffic,
            modes=dict(modes),
            refusals=modes.get("refused", 0),
            handoffs=int(handoffs or 0),
            emergencies=alerts.get(RedFlagLevel.EMERGENCY, 0),
            urgent=alerts.get(RedFlagLevel.URGENT, 0),
            drift_psi=drift.psi,
            drift_status=drift.status,
            under_covered=drift.under_covered,
            kb_gaps=drift.kb_gaps[:10],
        )

    def _llm(self, since: object) -> dict[str, PurposeStats]:
        rows = self.s.execute(
            select(LLMCall.purpose, LLMCall.latency_ms, LLMCall.status).where(
                LLMCall.at_utc >= since
            )
        )
        lat: dict[str, list[float]] = defaultdict(list)
        errors: Counter[str] = Counter()
        for purpose, latency, status in rows:
            lat[purpose].append(float(latency))
            if status is not LLMCallStatus.OK:
                errors[purpose] += 1
        return {
            p: PurposeStats(
                calls=len(v),
                errors=errors[p],
                p50_ms=round(percentile(v, 50), 1),
                p95_ms=round(percentile(v, 95), 1),
            )
            for p, v in sorted(lat.items())
        }
