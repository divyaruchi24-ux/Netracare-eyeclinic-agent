"""Live eval runs are traced per case into a separate Opik project (Phase 5)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from netracare.config import Settings
from netracare.evals.metrics import ExactMatch
from netracare.evals.runner import score_cases
from netracare.evals.schema import EvalCase
from netracare.observability import tracing
from netracare.observability.tracing import eval_case_span, eval_tracing, set_backend
from tests.llm_helpers import RecordingBackend


@pytest.fixture
def backend() -> Iterator[RecordingBackend]:
    b = RecordingBackend()
    set_backend(b)
    yield b
    set_backend(None)


def test_eval_case_span_is_the_root_of_the_case(backend: RecordingBackend) -> None:
    with (
        eval_case_span("eval.router_llm", case_id="rl-001", experiment="exp-1") as info,
        tracing.llm_span("llm.chat_router", model="m", prompt="p@v1", purpose="x", input={}),
    ):
        pass
    assert info == {}  # no Opik: no trace id
    root, child = backend.spans
    assert root["name"] == "eval.router_llm" and root["input"] == {"case_id": "rl-001"}
    assert "exp-1" in root["tags"] and root["output"] == {"case_id": "rl-001"}
    assert child["name"] == "llm.chat_router"


def test_eval_case_span_without_backend_is_a_no_op() -> None:
    set_backend(None)
    with eval_case_span("eval.x", case_id="c", experiment="e") as info:
        assert info == {}


def test_eval_tracing_needs_an_opik_key() -> None:
    with eval_tracing(Settings(_env_file=None, opik_api_key=None)) as on:  # type: ignore[call-arg]
        assert on is False


def test_score_cases_records_trace_ids() -> None:
    from contextlib import contextmanager

    @contextmanager
    def trace(case_id: str) -> Iterator[dict[str, str]]:
        yield {"trace_id": f"t-{case_id}"}

    def task(inp: dict[str, Any]) -> dict[str, Any]:
        return {"x": inp["x"]}

    cases = (EvalCase(id="a", input={"x": 1}, expected={"x": 1}),)
    tracer: Any = trace
    results, means, _ = score_cases(cases, task, [ExactMatch("x")], None, tracer)
    assert results[0].output == {"x": 1, "trace_id": "t-a"} and means == {"exact_x": 1.0}
