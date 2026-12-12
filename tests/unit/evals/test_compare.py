"""A/B experiments: variant parsing, isolation between runs, flipped cases, report, CLI."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from netracare.config import get_settings
from netracare.evals import __main__ as cli
from netracare.evals.compare import (
    Comparison,
    Variant,
    VariantError,
    applied,
    flipped_cases,
    run_comparison,
    to_markdown,
)
from netracare.evals.runner import CaseResult, ExperimentReport

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for k in ("PROMPT_PINS", "GROQ_MODEL_FAST", "JUDGE_MODEL", "RAG_MIN_CONFIDENCE"):
        monkeypatch.delenv(k, raising=False)
    get_settings.cache_clear()


def test_variant_parse() -> None:
    assert Variant.parse("current") == Variant("current", {})
    assert Variant.parse("prompt:intent_router@2").env == {"PROMPT_PINS": "intent_router=2"}
    combo = Variant.parse("prompt:intent_router@1+model:fast=x/y+setting:rag_min_confidence=0.6")
    assert combo.env == {
        "PROMPT_PINS": "intent_router=1",
        "GROQ_MODEL_FAST": "x/y",
        "RAG_MIN_CONFIDENCE": "0.6",
    }
    assert Variant.parse("model:judge=q").env == {"JUDGE_MODEL": "q"}
    for bad in ("prompt:x", "prompt:@2", "model:huge=x", "model:fast=", "setting:=1", "nope:1"):
        with pytest.raises(VariantError):
            Variant.parse(bad)


def test_overrides_isolated_between_runs() -> None:
    before = get_settings().groq_model_fast
    with applied(Variant.parse("model:fast=other/model+prompt:intent_router@1")):
        assert get_settings().groq_model_fast == "other/model"
        assert get_settings().pins == {"intent_router": 1}
    assert get_settings().groq_model_fast == before and "GROQ_MODEL_FAST" not in os.environ
    with pytest.raises(ValueError), applied(Variant.parse("setting:RAG_MIN_CONFIDENCE=abc")):
        pass  # invalid settings are rejected up front
    assert "RAG_MIN_CONFIDENCE" not in os.environ


def _report(scores: dict[str, dict[str, float]]) -> ExperimentReport:
    cases = [CaseResult(cid, s, {"intent": cid}) for cid, s in scores.items()]
    return ExperimentReport("s", "e", "v", len(cases), {}, {}, cases=cases)


def test_flipped_cases() -> None:
    a = _report({"1": {"m": 1.0}, "2": {"m": 0.0}, "3": {"m": 1.0}, "4": {"m": 1.0}})
    b = _report({"1": {"m": 1.0}, "2": {"m": 1.0}, "3": {"m": 0.5}})
    flips = flipped_cases(a, b)
    assert [(f["id"], f["direction"]) for f in flips] == [("2", "fixed"), ("3", "broken")]
    assert flips[0]["a_output"] == {"intent": "2"}


def test_markdown_report() -> None:
    c = Comparison(
        suite="router_llm", comparison_id="abc", a="current", b="prompt:intent_router@2",
        metrics={"exact_intent": {"a": 0.9, "b": 0.95, "delta": 0.05}},
        perf={"latency_ms_p95": {"a": 10.0, "b": 9.0, "delta": -1.0}},
        flipped=[{"id": "rl-1", "direction": "fixed", "a_output": {}, "b_output": {}}],
        experiments={"a": "x", "b": "y"},
    )  # fmt: skip
    md = to_markdown(c)
    assert "| exact_intent | 0.9000 | 0.9500 | 0.0500 |" in md and "**rl-1** fixed" in md
    empty = to_markdown(
        Comparison("s", "i", "a", "b", {"m": {"a": None, "b": 1.0, "delta": None}}, {})
    )
    assert "None: both variants" in empty and "| m | - | 1.0000 | - |" in empty


def test_run_comparison_offline(tmp_path: Path) -> None:
    (tmp_path / "evals/datasets").mkdir(parents=True)
    src = ROOT / "evals/datasets/booking_policy.jsonl"
    (tmp_path / "evals/datasets/booking_policy.jsonl").write_bytes(src.read_bytes())
    c = run_comparison("booking_policy", Variant.parse("current"),
                       Variant.parse("setting:DAILY_LLM_BUDGET_USD=2"), root=tmp_path)  # fmt: skip
    assert c.flipped == [] and c.metrics["set_reasons"]["delta"] == 0.0
    reports = sorted((tmp_path / "reports/evals").glob("booking_policy-*.json"))
    meta = [json.loads(r.read_text(encoding="utf-8"))["metadata"] for r in reports]
    assert {m["side"] for m in meta} == {"a", "b"} and {m["comparison_id"] for m in meta} == {
        c.comparison_id
    }
    assert list((tmp_path / "reports/evals").glob("compare-booking_policy-*.md"))


def test_cli_compare(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "evals/datasets").mkdir(parents=True)
    src = ROOT / "evals/datasets/booking_policy.jsonl"
    (tmp_path / "evals/datasets/booking_policy.jsonl").write_bytes(src.read_bytes())
    base = ["--root", str(tmp_path), "compare"]
    assert cli.main([*base, "booking_policy", "--b", "setting:DAILY_LLM_BUDGET_USD=3"]) == 0
    assert "flipped: 0" in capsys.readouterr().out
    assert cli.main([*base, "nope", "--b", "current"]) == 2
    assert cli.main([*base, "router_llm", "--b", "current"]) == 2  # live suite without --live
    assert cli.main([*base, "booking_policy", "--b", "bogus:1"]) == 2
