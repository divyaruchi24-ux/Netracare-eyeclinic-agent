"""Phase 7: in-process background jobs (Render's free tier has no cron)."""

from __future__ import annotations

import time
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from netracare.scheduler import JobScheduler, run_jobs_once


def test_one_tick_runs_every_job(app: FastAPI) -> None:
    out = run_jobs_once(app.state)
    assert set(out) == {"reminders", "overdue"}  # no lab configured in tests
    assert isinstance(out["reminders"], dict) and "reminder_day" in out["reminders"]


def test_a_failing_job_does_not_stop_the_others(app: FastAPI) -> None:
    class BrokenLab:
        def list_report_events(self, after_id: int) -> list[dict[str, Any]]:
            raise RuntimeError("lab down")

    app.state.lab_port = BrokenLab()
    out = run_jobs_once(app.state)
    assert out["lab_sync"] == {"error": "RuntimeError"}
    assert "reminder_day" in out["reminders"]  # still ran


def test_scheduler_ticks_and_stops(app: FastAPI) -> None:
    ticks: list[float] = []
    import netracare.scheduler as sched

    original = sched.run_jobs_once
    sched.run_jobs_once = lambda state: ticks.append(time.monotonic()) or {}  # type: ignore[assignment,func-returns-value]
    try:
        s = JobScheduler(app.state, interval_min=0.001)  # 60 ms
        s.start()
        time.sleep(0.4)
        s.stop()
        n = len(ticks)
        time.sleep(0.2)
    finally:
        sched.run_jobs_once = original  # type: ignore[assignment]
    assert n >= 2 and len(ticks) == n  # ticked, then stopped


def test_lifespan_starts_the_scheduler_when_configured(app: FastAPI) -> None:
    app.state.settings = app.state.settings.model_copy(update={"jobs_interval_min": 60})
    with TestClient(app) as c:
        assert c.get("/health").status_code == 200
        import threading

        assert any(t.name == "netracare-jobs" for t in threading.enumerate())
