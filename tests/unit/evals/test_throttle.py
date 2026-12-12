"""Live-eval TPM throttle: waits before a call that would exceed the per-model window."""

from __future__ import annotations

from netracare.evals.throttle import TPMThrottle
from netracare.llm.providers import FakeProvider
from netracare.llm.types import ChatMessage, LLMRequest
from tests.llm_helpers import resp


def _req(model: str = "m") -> LLMRequest:
    return LLMRequest(model=model, messages=[ChatMessage("user", "x" * 400)], max_tokens=100)


def test_throttle_waits_when_the_window_is_full() -> None:
    now = [0.0]
    slept: list[float] = []

    def sleep(s: float) -> None:
        slept.append(s)
        now[0] += s

    fake = FakeProvider([resp("a", tin=600, tout=200)] * 4)
    t = TPMThrottle(fake, tpm_limit=900, sleep=sleep, clock=lambda: now[0])
    t.complete(_req())  # 800 used at t=0
    t.complete(_req("other"))  # another model: its own window, no wait
    assert slept == []
    now[0] = 10.0
    t.complete(_req())  # 800 + 200 estimate > 900: wait until t=60
    assert slept == [50.0] and t.waited_s == 50.0
    assert t.name == "fake" and t.requests is fake.requests  # passthrough attributes


def test_usage_falls_back_to_the_estimate() -> None:
    fake = FakeProvider([resp("a", tin=0, tout=0)])
    t = TPMThrottle(fake, tpm_limit=5000, sleep=lambda s: None, clock=lambda: 0.0)
    t.complete(_req())
    assert t._in_window("m", 0.0) == 200  # 400 chars / 4 + 100 max tokens
