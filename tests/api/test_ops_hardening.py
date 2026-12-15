"""Phase 7 ops hardening: the runtime LLM kill switch, the budget warning, trace sampling."""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from netracare.db.models import AuditLog, LLMCall
from netracare.domain.enums import LLMCallStatus
from netracare.llm.providers import FakeProvider
from tests.fixtures_api import Headers, patient_email


def test_kill_switch_turns_every_llm_call_off_and_survives_restart(
    app: FastAPI,
    client: TestClient,
    admin_headers: Headers,
    login: Callable[..., Headers],
    use_llm: Callable[..., FakeProvider],
    db: Session,
) -> None:
    fake = use_llm()  # any LLM call would be recorded here
    st = client.get("/admin/llm-switch", headers=admin_headers).json()
    assert st["enabled"] is True and "ratio" in st["budget"]
    off = client.post(
        "/admin/llm-switch", headers=admin_headers, json={"enabled": False, "reason": "cost spike"}
    ).json()
    assert off["enabled"] is False and off["reason"] == "cost spike"
    h = login(patient_email("P010"))
    sid = client.post("/chat/sessions", headers=h).json()["id"]
    r = client.post(
        f"/chat/sessions/{sid}/messages", headers=h, json={"text": "what are your opening hours?"}
    ).json()
    assert r["mode"] in ("extractive", "fixed", "refused") and fake.calls == 0  # no LLM call
    app.state.llm_switch_enabled = None  # a restart: the cache is gone, the audit log decides
    assert client.get("/admin/llm-switch", headers=admin_headers).json()["enabled"] is False
    from netracare.api.deps import llm_enabled_now

    assert llm_enabled_now(app.state) is False
    rows = list(db.scalars(select(AuditLog).where(AuditLog.action == "admin.llm_switch")))
    assert rows and rows[-1].reason == "cost spike"
    on = client.post(
        "/admin/llm-switch", headers=admin_headers, json={"enabled": True, "reason": "resolved"}
    )
    assert on.json()["enabled"] is True and app.state.llm_switch_enabled is True
    bad = client.post("/admin/llm-switch", headers=admin_headers, json={"enabled": False})
    assert bad.status_code == 422  # a reason is required


def test_budget_warning(
    client: TestClient, admin_headers: Headers, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    from netracare.llm import budget

    status = client.get("/admin/llm-switch", headers=admin_headers).json()["budget"]
    assert status["warning"] is False
    daily = Decimal(str(status["daily_budget_usd"]))
    db.add(
        LLMCall(request_id="x", purpose="chat_answer", prompt_id="p", prompt_version=1,
                prompt_hash="h", model="m", cost_usd=daily * Decimal("0.85"), latency_ms=1,
                status=LLMCallStatus.OK)
    )  # fmt: skip
    db.commit()
    status = client.get("/admin/llm-switch", headers=admin_headers).json()["budget"]
    assert status["warning"] is True and status["ratio"] >= 0.85
    budget._warned_days.clear()
    from netracare.config import Settings
    from netracare.domain.clock import SystemClock

    guard = budget.BudgetGuard(db, SystemClock(), Settings(_env_file=None))  # type: ignore[call-arg]
    seen: list[dict[str, Any]] = []
    orig = budget.log.warning
    budget.log.warning = lambda event, **kw: seen.append({"event": event, **kw})  # type: ignore[method-assign]
    try:
        guard.check()
        guard.check()
    finally:
        budget.log.warning = orig  # type: ignore[method-assign]
    assert [e["event"] for e in seen] == ["llm.budget_warning"]  # once per day


def test_trace_sampling() -> None:
    from netracare.observability import tracing
    from tests.llm_helpers import RecordingBackend

    rec = RecordingBackend()
    tracing.set_backend(rec)
    try:
        traced_fn = tracing.traced("demo.span")(lambda: 1)
        token = tracing.sample_request("req-aaaaaaaa", 0.0)
        traced_fn()
        tracing.reset_sample(token)
        assert rec.spans == []  # not sampled: nothing recorded
        token = tracing.sample_request("req-aaaaaaaa", 1.0)
        traced_fn()
        tracing.reset_sample(token)
        traced_fn()  # outside a request (jobs, evals): always traced
        assert len(rec.spans) == 2
        import uuid

        kept = 0
        for _ in range(2000):
            token = tracing.sample_request(str(uuid.uuid4()), 0.5)
            kept += tracing._sampled.get()
            tracing.reset_sample(token)
        assert 850 < kept < 1150  # about half of the requests at rate 0.5
    finally:
        tracing.set_backend(None)


def test_work_factor_setter() -> None:
    from netracare.security import passwords

    with pytest.raises(ValueError):
        passwords.set_work_factor(1000)
    original = passwords._N
    passwords.set_work_factor(2**10)
    try:
        h = passwords.hash_password("secret-pass")
        assert "$1024$" in h and passwords.verify_password("secret-pass", h)
    finally:
        passwords.set_work_factor(original)
