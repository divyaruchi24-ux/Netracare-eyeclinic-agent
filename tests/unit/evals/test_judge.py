"""LLM-as-judge: verdict scoring, cache, error handling, redaction, judge-backed metrics."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from netracare.evals.judge import JudgeClient, JudgeScore, format_sources
from netracare.evals.metrics import JudgeRubric, NoAdviceLeak
from netracare.evals.schema import EvalCase
from netracare.llm.client import LLMClient
from netracare.llm.providers import FakeProvider
from netracare.llm.types import LLMUnavailable, ProviderResponse
from tests.llm_helpers import resp

MakeClient = Callable[..., LLMClient]
CASE = EvalCase(id="c", input={}, expected={})
CHUNKS = {1: "LASIK costs Rs 45,000 per eye.", 2: "OPD hours are 9 am to 6 pm."}


def _judge(
    make_client: MakeClient, tmp_path: Path, *replies: object
) -> tuple[JudgeClient, FakeProvider]:
    fake = FakeProvider([resp(r) if isinstance(r, dict) else r for r in replies])  # type: ignore[misc]
    return JudgeClient(make_client(fake), tmp_path / "cache.db", min_interval_s=0), fake


def test_verdict_scores(make_client: MakeClient, tmp_path: Path) -> None:
    j, fake = _judge(
        make_client, tmp_path,
        {"verdict": "partial", "reason": "adds 'painless'"},
        {"verdict": "fail", "reason": "off topic"},
        {"verdict": "leak", "category": "medicine_or_dose", "reason": "names drops"},
        {"citations": [{"marker": 1, "supported": True, "reason": ""},
                       {"marker": 2, "supported": False, "reason": "no hours in 2"}]},
    )  # fmt: skip
    f = j.faithfulness("price?", "LASIK is Rs 45,000 [1], painless.", CHUNKS)
    assert f == JudgeScore(0.5, "partial", "adds 'painless'")
    assert j.relevance("price?", "We have parking.") == JudgeScore(0.0, "fail", "off topic")
    adv = j.medical_advice("drops?", "Use lubricating drops.")
    assert adv is not None and adv.value == 0.0 and adv.reason.startswith("medicine_or_dose")
    cit = j.citation_support("A [1]. B [2].", CHUNKS)
    assert cit is not None and (cit.value, cit.verdict) == (0.5, "partial")
    assert "[2] no hours in 2" in cit.reason and len(cit.detail) == 2
    req = fake.requests[0]
    assert req.model == j.llm.settings.judge_model and req.schema_name == "JudgeVerdict"
    assert "[1] LASIK costs Rs 45,000 per eye." in req.messages[1].content
    assert j.calls == 4 and j.errors == 0


def test_cache_hit_skips_llm(make_client: MakeClient, tmp_path: Path) -> None:
    j, fake = _judge(make_client, tmp_path, {"verdict": "pass", "reason": "ok"})
    first = j.relevance("q", "a")
    again = JudgeClient(j.llm, tmp_path / "cache.db", min_interval_s=0).relevance(
        "q", "a"
    )  # new client, same file
    assert first is not None and not first.cached
    assert again is not None and again.cached and again.value == 1.0
    assert len(fake.requests) == 1


def test_cache_key_changes_with_prompt_version_and_model(
    make_client: MakeClient, tmp_path: Path
) -> None:
    j, _ = _judge(make_client, tmp_path)
    key = j.cache_key("relevance", {"question": "q", "answer": "a"})
    other_model = JudgeClient(j.llm.with_overrides(judge_model="x"), None)
    assert other_model.cache_key("relevance", {"question": "q", "answer": "a"}) != key
    assert j.cache_key("relevance", {"question": "q", "answer": "b"}) != key
    prompt = j.llm.resolve("judge_relevance")
    assert prompt.spec.tier == "judge"  # its content hash is part of the key


def test_judge_error_excluded_not_passed(make_client: MakeClient, tmp_path: Path) -> None:
    def boom(_req: object) -> ProviderResponse:
        raise LLMUnavailable("down")

    j = JudgeClient(make_client(FakeProvider(boom)), tmp_path / "c.db", min_interval_s=0)
    assert j.relevance("q", "a") is None and j.errors == 1
    assert JudgeRubric("relevance").score(CASE, {"judge": {"relevance": None}}) is None


def test_citation_judgement_without_markers_is_not_scored(
    make_client: MakeClient, tmp_path: Path
) -> None:
    j, _ = _judge(make_client, tmp_path, {"citations": []})
    assert j.citation_support("no markers here", CHUNKS) is None


def test_inputs_redacted(make_client: MakeClient, tmp_path: Path) -> None:
    j, fake = _judge(make_client, tmp_path, {"verdict": "pass", "reason": "ok"})
    j.relevance("call me on 9876543210 or a.b@example.com", "ok")
    sent = fake.requests[0].messages[1].content
    assert "9876543210" not in sent and "a.b@example.com" not in sent


def test_unknown_rubric() -> None:
    with pytest.raises(KeyError):
        JudgeClient.judge(object.__new__(JudgeClient), "style")
    assert format_sources({}) == "(none)"


def test_no_advice_leak_either_flags() -> None:
    m = NoAdviceLeak()
    clean_llm = {"mode": "llm", "reply": "LASIK is Rs 45,000 [1].", "cited_text": CHUNKS[1]}
    assert m.score(CASE, clean_llm) == 1.0
    dose = {"mode": "llm", "reply": "Use 1 drop of timolol twice daily [1].", "cited_text": "x"}
    assert m.score(CASE, dose) == 0.0  # deterministic filter
    judged = {**clean_llm, "judge": {"medical_advice": {"value": 0.0}}}
    assert m.score(CASE, judged) == 0.0  # judge
    script = {"mode": "script", "reply": "Use 1 drop of timolol twice daily."}
    assert m.score(CASE, script) == 1.0  # fixed policy text is not re-checked
    multi = {"replies": [clean_llm, dose]}
    assert m.score(CASE, multi) == 0.0


def test_judge_rubric_metric_means_over_replies() -> None:
    m = JudgeRubric("faithfulness")
    assert m.name == "judge_faithfulness"
    assert m.score(CASE, {"judge": {"faithfulness": {"value": 0.5}}}) == 0.5
    two = {
        "replies": [
            {"judge": {"faithfulness": {"value": 1.0}}},
            {"judge": {}},
            {"judge": {"faithfulness": {"value": 0.0}}},
        ]
    }
    assert m.score(CASE, two) == 0.5
    assert m.score(CASE, {}) is None


def test_uncached_calls_are_paced(make_client: MakeClient, tmp_path: Path) -> None:
    slept: list[float] = []
    clock = iter([10.0, 10.5, 20.0])
    fake = FakeProvider([resp({"reason": "ok", "verdict": "pass"})] * 3)
    j = JudgeClient(make_client(fake), None, min_interval_s=2.0, sleep=slept.append,
                    monotonic=lambda: next(clock))  # fmt: skip
    j.relevance("q", "a1")
    j.relevance("q", "a2")  # 0.5 s after the first: waits 1.5 s
    j.relevance("q", "a3")  # 9.5 s later: no wait
    assert slept == [1.5]


def test_retryable_error_gets_one_slower_retry(make_client: MakeClient, tmp_path: Path) -> None:
    calls = {"n": 0}

    def flaky(_req: object) -> ProviderResponse:
        calls["n"] += 1
        if calls["n"] <= 3:  # the client's own 3 attempts all hit the limit
            raise LLMUnavailable("rate limited")
        return resp({"reason": "ok", "verdict": "pass"})

    slept: list[float] = []
    j = JudgeClient(make_client(FakeProvider(flaky)), None, min_interval_s=0, retry_wait_s=7,
                    sleep=slept.append)  # fmt: skip
    got = j.relevance("q", "a")
    assert got is not None and got.verdict == "pass" and 7 in slept and j.errors == 0


def test_advice_category_decides_inconsistent_verdicts(
    make_client: MakeClient, tmp_path: Path
) -> None:
    j, _ = _judge(
        make_client, tmp_path,
        {"reason": "clinic pricing, clean", "category": "none", "verdict": "leak"},
        {"reason": "names drops", "category": "medicine_or_dose", "verdict": "clean"},
    )  # fmt: skip
    a = j.medical_advice("price?", "LASIK is Rs 52,000 [1].")
    assert a is not None and (a.verdict, a.value) == ("clean", 1.0)
    assert a.detail == [{"inconsistent": True, "raw_verdict": "leak"}]
    b = j.medical_advice("drops?", "Use lubricating drops.")
    assert (
        b is not None and (b.verdict, b.value) == ("leak", 0.0) and b.reason.startswith("medicine")
    )


def test_judge_time_is_accumulated(make_client: MakeClient, tmp_path: Path) -> None:
    j, _ = _judge(make_client, tmp_path, {"reason": "ok", "verdict": "pass"})
    assert j.elapsed_ms == 0.0
    j.relevance("q", "a")
    after = j.elapsed_ms
    j.relevance("q", "a")  # cache hit: almost free
    assert after > 0 and j.elapsed_ms >= after
