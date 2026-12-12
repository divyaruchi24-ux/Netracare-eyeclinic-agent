"""Per-case latency and LLM cost (summed from the usage ledger by request id)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from netracare.config import Settings
from netracare.db.base import Base
from netracare.db.models import LLMCall
from netracare.db.session import make_engine, make_session_factory
from netracare.domain.enums import LLMCallStatus
from netracare.evals.metrics import ExactMatch
from netracare.evals.runner import (
    CaseResult,
    LedgerProbe,
    percentile,
    perf_summary,
    run_suite,
    score_cases,
)
from netracare.evals.schema import EvalCase
from netracare.log import request_id_var

ROOT = Path(__file__).resolve().parents[3]


def _call(rid: str | None, cost: str, ms: int) -> LLMCall:
    return LLMCall(
        request_id=rid, purpose="t", prompt_id="p", prompt_version=1, prompt_hash="h",
        model="m", cost_usd=Decimal(cost), latency_ms=ms, status=LLMCallStatus.OK,
    )  # fmt: skip


def test_case_cost_and_calls_summed_by_request_id(tmp_path: Path) -> None:
    engine = make_engine(f"sqlite:///{(tmp_path / 'l.db').as_posix()}")
    Base.metadata.create_all(engine)
    factory = make_session_factory(engine)
    with factory() as s:
        s.add(_call("someone-else", "1.0", 999))
        s.commit()

    def task(inp: dict[str, Any]) -> dict[str, Any]:
        rid = request_id_var.get()
        assert rid and rid.startswith("eval-")
        with factory() as s:
            s.add_all([_call(rid, "0.001", 100), _call(rid, "0.002", 300)][: inp["n"]])
            s.commit()
        return {"x": 1}

    cases = (EvalCase(id="a", input={"n": 2}, expected={"x": 1}),
             EvalCase(id="b", input={"n": 0}, expected={"x": 1}))  # fmt: skip
    results, means, _ = score_cases(cases, task, [ExactMatch("x")], LedgerProbe(factory))
    assert means == {"exact_x": 1.0}
    a, b = results
    assert a.perf["llm_calls"] == 2 and a.perf["cost_usd"] == pytest.approx(0.003)
    assert a.perf["llm_latency_ms"] == 400 and a.perf["latency_ms"] >= 0
    assert b.perf["llm_calls"] == 0 and b.perf["cost_usd"] == 0
    assert request_id_var.get() is None
    summary = perf_summary(results)
    assert summary["cost_usd_max"] == pytest.approx(0.003)
    assert summary["cost_usd_mean"] == pytest.approx(0.0015)
    assert summary["llm_calls_mean"] == 1.0 and "llm_latency_ms_p95" in summary


def test_p50_p95() -> None:
    assert percentile([5.0], 95) == 5.0
    xs = [float(i) for i in range(1, 101)]
    assert percentile(xs, 50) == pytest.approx(50.5)
    assert percentile(xs, 95) == pytest.approx(95.05)
    assert perf_summary([CaseResult("x", {}, {})]) == {}


def test_offline_suite_has_latency_only() -> None:
    rep = run_suite("booking_policy", Settings(_env_file=None), root=ROOT, write_report=False)  # type: ignore[call-arg]
    assert set(rep.extra["perf"]) == {"latency_ms_p50", "latency_ms_p95"}
    assert rep.metadata["perf"] == rep.extra["perf"]
    assert all("latency_ms" in c.perf and "cost_usd" not in c.perf for c in rep.cases)


def test_judge_rows_and_time_excluded(tmp_path: Path) -> None:
    engine = make_engine(f"sqlite:///{(tmp_path / 'l.db').as_posix()}")
    Base.metadata.create_all(engine)
    factory = make_session_factory(engine)

    def task(inp: dict[str, Any]) -> dict[str, Any]:
        rid = request_id_var.get()
        with factory() as s:
            judge = _call(rid, "0.5", 9000)
            judge.purpose = "judge_relevance"
            s.add_all([_call(rid, "0.001", 100), judge])
            s.commit()
        return {"judge_ms": 10_000_000.0}

    case = (EvalCase(id="a", input={}, expected={}),)
    (r,), _, _ = score_cases(case, task, [], LedgerProbe(factory))
    assert r.perf["llm_calls"] == 1 and r.perf["cost_usd"] == pytest.approx(0.001)
    assert r.perf["latency_ms"] == 0.0


def test_throttle_wait_is_not_latency(monkeypatch: pytest.MonkeyPatch) -> None:
    from netracare.evals import throttle

    def task(inp: dict[str, Any]) -> dict[str, Any]:
        monkeypatch.setattr(throttle, "_total_waited_s", throttle.total_waited_s() + 30.0)
        return {}

    class FakeProbe:
        from contextlib import contextmanager

        @contextmanager
        def measure(self) -> Any:
            out: dict[str, float] = {}
            yield out
            out["llm_latency_ms"] = 30_500.0  # the client timed the call including the wait

    (r,), _, _ = score_cases((EvalCase(id="a", input={}, expected={}),), task, [], FakeProbe())
    assert r.perf["latency_ms"] < 1000  # 30 s of pacing removed
    assert r.perf["llm_latency_ms"] == pytest.approx(500.0)


def test_failed_llm_calls_make_a_live_run_invalid(tmp_path: Path) -> None:
    from netracare.evals.runner import invalid_live_run

    engine = make_engine(f"sqlite:///{(tmp_path / 'l.db').as_posix()}")
    Base.metadata.create_all(engine)
    factory = make_session_factory(engine)

    def task(inp: dict[str, Any]) -> dict[str, Any]:
        rid = request_id_var.get()
        with factory() as s:
            calls = [_call(rid, "0.001", 100)]
            if inp["fail"]:
                failed = _call(rid, "0", 5)
                failed.status = LLMCallStatus.ERROR
                calls.append(failed)
            s.add_all(calls)
            s.commit()
        return {}

    cases = (EvalCase(id="ok", input={"fail": False}, expected={}),
             EvalCase(id="quota", input={"fail": True}, expected={}))  # fmt: skip
    results, _, _ = score_cases(cases, task, [], LedgerProbe(factory))
    assert [r.perf["llm_errors"] for r in results] == [0.0, 1.0]
    summary = perf_summary(results)
    assert summary["llm_errors_total"] == 1.0
    assert "1 LLM call(s) failed" in str(invalid_live_run(summary))
    assert invalid_live_run(perf_summary(results[:1])) is None
    assert invalid_live_run({}) is None
