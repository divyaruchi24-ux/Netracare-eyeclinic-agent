"""Tokens-per-minute throttle for live evals (Phase 5).

Groq's free tier allows about 8,000 tokens per minute per model. Live suites send hundreds of
calls back to back; without pacing, calls hit 429s, the client's retries run out, and the app's
keyword fallbacks answer instead, so the eval measures the fallback rather than the model.
This wrapper keeps each model's usage in a sliding 60-second window under `tpm_limit`, waiting
before a call that would exceed it. Production does not use it (real traffic is sparse and
degrades gracefully by design).
"""

from __future__ import annotations

import time
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass, field

from netracare.llm.providers import LLMProvider
from netracare.llm.types import LLMRequest, ProviderResponse

WINDOW_S = 60.0
_total_waited_s = 0.0


def total_waited_s() -> float:
    """Seconds every throttle in this process has slept so far. The eval runner subtracts the
    wait during a case from its latency: pacing for the free tier is not model latency."""
    return _total_waited_s


@dataclass
class TPMThrottle:
    inner: LLMProvider
    tpm_limit: int = 7000
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic
    _used: dict[str, deque[tuple[float, int]]] = field(default_factory=lambda: defaultdict(deque))
    waited_s: float = 0.0

    @property
    def name(self) -> str:
        return str(getattr(self.inner, "name", "throttled"))

    def _estimate(self, request: LLMRequest) -> int:
        chars = sum(len(m.content) for m in request.messages)
        return chars // 4 + (request.max_tokens or 0)

    def _in_window(self, model: str, now: float) -> int:
        q = self._used[model]
        while q and now - q[0][0] >= WINDOW_S:
            q.popleft()
        return sum(t for _, t in q)

    def complete(self, request: LLMRequest) -> ProviderResponse:
        global _total_waited_s
        need = min(self._estimate(request), self.tpm_limit)
        now = self.clock()
        while self._in_window(request.model, now) + need > self.tpm_limit:
            oldest = self._used[request.model][0][0]
            wait = max(WINDOW_S - (now - oldest), 0.05)
            self.sleep(wait)
            self.waited_s += wait
            _total_waited_s += wait
            now = self.clock()
        resp = self.inner.complete(request)
        used = (resp.input_tokens + resp.output_tokens) or need
        self._used[request.model].append((self.clock(), used))
        return resp

    def __getattr__(self, item: str) -> object:  # e.g. the Groq client for diagnostics
        return getattr(self.inner, item)
