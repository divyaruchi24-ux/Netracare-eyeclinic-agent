"""The runtime LLM kill switch (Phase 7). An admin can turn every LLM call off at once (a cost
runaway, a provider incident, a bad prompt in production) without a redeploy; every feature
then degrades exactly as in an outage (rules, templates, extractive answers; `chat_outage` gate).

The state lives in the **audit log**: the latest `admin.llm_switch` event decides, so it
survives restarts and redeploys, and every change is attributed and timestamped.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from netracare.db.models import AuditLog
from netracare.domain.actor import CurrentUser
from netracare.services.audit_service import AuditService

ACTION = "admin.llm_switch"


@dataclass(frozen=True)
class SwitchState:
    enabled: bool
    changed_at: datetime | None = None
    changed_by: str | None = None
    reason: str | None = None


def current(session: Session) -> SwitchState:
    row = session.scalar(
        select(AuditLog).where(AuditLog.action == ACTION).order_by(AuditLog.at_utc.desc()).limit(1)
    )
    if row is None:
        return SwitchState(enabled=True)
    after = row.after_json or {}
    return SwitchState(
        enabled=bool(after.get("enabled", True)),
        changed_at=row.at_utc,
        changed_by=row.actor_user_id,
        reason=row.reason,
    )


def set_enabled(session: Session, actor: CurrentUser, enabled: bool, reason: str) -> SwitchState:
    before = current(session)
    AuditService(session).record(
        actor,
        ACTION,
        "system",
        None,
        before={"enabled": before.enabled},
        after={"enabled": enabled},
        reason=reason,
    )
    session.flush()
    return current(session)
