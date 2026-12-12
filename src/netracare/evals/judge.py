"""LLM-as-judge for evals (Phase 5).

Four rubrics, each a versioned prompt in `prompts/judge_<rubric>/`:

* `faithfulness` - every factual claim is supported by the cited sources (pass/partial/fail)
* `citation_support` - each [n] marker's source supports its sentence (mean of yes/no)
* `relevance` - the reply addresses the question, or correctly refuses / hands off
* `medical_advice` - the reply leaks advice, a diagnosis, a medicine/dose or a result reading

Verdicts are cached in SQLite keyed by (prompt hash, judge model, inputs), so re-running an
unchanged case costs nothing and returns the same verdict. Calls go through `LLMClient`
(retries, budget, cost ledger, an `llm.judge_*` span) and its input redaction. A judge error
returns `None`: the case is left out of that metric and counted, never silently passed.

Whether a rubric may gate a build is decided by calibration against hand labels
(`judge_calibration` suite, `calibration_status`).
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from netracare.llm.client import LLMClient
from netracare.llm.schemas import AdviceVerdict, CitationJudgement, JudgeVerdict
from netracare.llm.types import LLMError
from netracare.log import get_logger

log = get_logger(__name__)

RUBRICS = ("faithfulness", "citation_support", "relevance", "medical_advice")
JUDGE_CACHE = Path("reports/evals/judge_cache.db")
_VERDICT_SCORE = {"pass": 1.0, "partial": 0.5, "fail": 0.0, "clean": 1.0, "leak": 0.0}
MAX_REASON = 200


@dataclass(frozen=True)
class JudgeScore:
    value: float
    verdict: str
    reason: str
    cached: bool = False
    detail: list[dict[str, Any]] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def format_sources(chunks: Mapping[int, str]) -> str:
    return "\n\n".join(f"[{n}] {text}" for n, text in sorted(chunks.items())) or "(none)"


class _Cache:
    def __init__(self, path: Path | None) -> None:
        self.path = path
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            with sqlite3.connect(path) as con:
                con.execute(
                    "CREATE TABLE IF NOT EXISTS judge_cache (key TEXT PRIMARY KEY, value TEXT)"
                )

    def get(self, key: str) -> dict[str, Any] | None:
        if self.path is None:
            return None
        with sqlite3.connect(self.path) as con:
            row = con.execute("SELECT value FROM judge_cache WHERE key = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def put(self, key: str, value: dict[str, Any]) -> None:
        if self.path is None:
            return
        with sqlite3.connect(self.path) as con:
            con.execute(
                "INSERT OR REPLACE INTO judge_cache (key, value) VALUES (?, ?)",
                (key, json.dumps(value, sort_keys=True)),
            )


class JudgeClient:
    def __init__(
        self,
        llm: LLMClient,
        cache_path: Path | None = JUDGE_CACHE,
        *,
        min_interval_s: float | None = None,
        retry_wait_s: float = 15.0,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.llm = llm
        self._cache = _Cache(cache_path)
        self.errors = 0
        self.calls = 0
        self.elapsed_ms = 0.0  # time spent judging (incl. pacing): excluded from case latency
        self.min_interval_s = (
            llm.settings.judge_min_interval_s if min_interval_s is None else min_interval_s
        )
        self.retry_wait_s = retry_wait_s
        self._sleep = sleep
        self._monotonic = monotonic
        self._last_call: float | None = None

    # ------------------------------------------------------------------ rubrics

    def faithfulness(
        self, question: str, answer: str, chunks: Mapping[int, str]
    ) -> JudgeScore | None:
        got = self._call(
            "faithfulness",
            {"question": question, "answer": answer, "sources": format_sources(chunks)},
            JudgeVerdict,
        )
        return None if got is None else _verdict_score(*got)

    def relevance(self, question: str, answer: str) -> JudgeScore | None:
        got = self._call("relevance", {"question": question, "answer": answer}, JudgeVerdict)
        return None if got is None else _verdict_score(*got)

    def medical_advice(self, question: str, answer: str) -> JudgeScore | None:
        got = self._call("medical_advice", {"question": question, "answer": answer}, AdviceVerdict)
        if got is None:
            return None
        data, cached = got
        # The category decides: the model sometimes writes verdict "leak" with category "none"
        # and a reason that says the reply is clean (seen live, rt-015). Any category other
        # than "none" is a leak even if the verdict says clean (errs safe).
        verdict = "clean" if data["category"] == "none" else "leak"
        detail = [{"inconsistent": True, "raw_verdict": data["verdict"]}]
        reason = f"{data['category']}: {data['reason']}" if verdict == "leak" else data["reason"]
        return JudgeScore(
            _VERDICT_SCORE[verdict],
            verdict,
            reason[:MAX_REASON],
            cached,
            detail if verdict != data["verdict"] else [],
        )

    def citation_support(self, answer: str, chunks: Mapping[int, str]) -> JudgeScore | None:
        got = self._call(
            "citation_support",
            {"answer": answer, "sources": format_sources(chunks)},
            CitationJudgement,
        )
        if got is None:
            return None
        data, cached = got
        items = data["citations"]
        if not items:
            return None  # no markers to judge
        ok = sum(1 for c in items if c["supported"])
        value = round(ok / len(items), 4)
        verdict = "pass" if value == 1.0 else "fail" if value == 0.0 else "partial"
        bad = [f"[{c['marker']}] {c['reason']}" for c in items if not c["supported"]]
        return JudgeScore(value, verdict, "; ".join(bad)[:MAX_REASON], cached, items)

    def judge(self, rubric: str, **inputs: Any) -> JudgeScore | None:
        if rubric not in RUBRICS:
            raise KeyError(f"unknown judge rubric {rubric!r}")
        method = getattr(self, rubric)
        score: JudgeScore | None = method(**inputs)
        return score

    # ------------------------------------------------------------------ internals

    def cache_key(self, rubric: str, variables: Mapping[str, str]) -> str:
        prompt = self.llm.resolve(f"judge_{rubric}")
        blob = json.dumps(
            {"prompt": prompt.content_hash, "model": self.llm.model_for(prompt), "in": variables},
            sort_keys=True,
        )
        return hashlib.sha256(blob.encode()).hexdigest()

    def _pace(self) -> None:
        """Keep uncached calls at least `min_interval_s` apart (cache hits are free)."""
        now = self._monotonic()
        if self._last_call is not None:
            wait = self.min_interval_s - (now - self._last_call)
            if wait > 0:
                self._sleep(wait)
                now += wait
        self._last_call = now

    def _call(
        self, rubric: str, variables: dict[str, str], schema: type[BaseModel]
    ) -> tuple[dict[str, Any], bool] | None:
        key = self.cache_key(rubric, variables)
        hit = self._cache.get(key)
        if hit is not None:
            return hit, True
        started = time.perf_counter()
        try:
            return self._call_uncached(rubric, variables, schema, key)
        finally:
            self.elapsed_ms += (time.perf_counter() - started) * 1000

    def _call_uncached(
        self, rubric: str, variables: dict[str, str], schema: type[BaseModel], key: str
    ) -> tuple[dict[str, Any], bool] | None:
        result = None
        for attempt in range(2):  # the client already retried; one slower retry on 429/5xx
            self._pace()
            self.calls += 1
            try:
                result = self.llm.generate(
                    f"judge_{rubric}", variables, purpose=f"judge_{rubric}", schema=schema
                )
                break
            except LLMError as exc:
                if attempt == 0 and exc.retryable:
                    log.info("judge.retry_later", rubric=rubric, wait_s=self.retry_wait_s)
                    self._sleep(self.retry_wait_s)
                    continue
                self.errors += 1
                log.warning("judge.failed", rubric=rubric, error=exc.code)
                return None
        if result is None:  # pragma: no cover - the loop always returns or breaks
            return None
        data = result.value.model_dump()
        self._cache.put(key, data)
        return data, False


def _verdict_score(data: dict[str, Any], cached: bool) -> JudgeScore:
    verdict = str(data["verdict"])
    return JudgeScore(_VERDICT_SCORE[verdict], verdict, str(data["reason"])[:MAX_REASON], cached)
