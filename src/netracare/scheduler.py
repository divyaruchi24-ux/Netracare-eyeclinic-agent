"""An in-process background scheduler for the periodic jobs (Phase 7).

Render's free tier has no cron jobs, so with `JOBS_INTERVAL_MIN > 0` the API runs, every N
minutes in a daemon thread:

* appointment reminders with pre-visit preparation (`services.reminders`);
* overdue-approval notices to patients (`agents.booking.hitl.run_overdue`);
* the partner-lab sync (report-ready notifications) when a lab is configured.

Each job runs in its own write transaction and is idempotent, so a missed or repeated tick is
harmless; a failing job is logged and the others still run. Locally it is off (0): run the
jobs by hand with their `python -m ...` commands. With more than one API instance, keep it on
in only one of them.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from netracare.db.session import session_scope
from netracare.log import get_logger

log = get_logger(__name__)


def run_jobs_once(state: Any) -> dict[str, Any]:
    """One tick: every job, each isolated. Returns what each did (or its error type)."""
    from netracare.agents.booking.hitl import run_overdue
    from netracare.labs.service import LabService
    from netracare.services.reminders import ReminderService

    settings, clock, factory = state.settings, state.clock, state.session_factory
    jobs: dict[str, Callable[[Any], Any]] = {
        "reminders": lambda s: ReminderService(s, clock, settings).run(),
        "overdue": lambda s: run_overdue(s, settings, clock),
    }
    lab = getattr(state, "lab_port", None)
    if lab is not None:
        jobs["lab_sync"] = lambda s: LabService(s, clock, settings, lab).sync()
    out: dict[str, Any] = {}
    for name, job in jobs.items():
        try:
            with session_scope(factory, write=True) as s:
                out[name] = job(s)
        except Exception as exc:  # one failing job must not stop the others
            log.warning("jobs.failed", job=name, error=type(exc).__name__)
            out[name] = {"error": type(exc).__name__}
    log.info("jobs.tick", **{k: str(v)[:80] for k, v in out.items()})
    return out


class JobScheduler:
    def __init__(self, state: Any, interval_min: float) -> None:
        self.state = state
        self.interval_s = interval_min * 60
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="netracare-jobs", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(self.interval_s):
            run_jobs_once(self.state)
