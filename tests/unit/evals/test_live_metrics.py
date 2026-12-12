"""Unit tests for metrics that only live suites exercise (scored on hand-made outputs)."""

from __future__ import annotations

from netracare.evals.metrics import (
    AnsweredWithExpectedSource,
    CitationValid,
    ExpectedText,
    NoAdvice,
    NumbersGrounded,
    RefusedWhenExpected,
    StandaloneContains,
    cohens_kappa,
    macro_f1,
)
from netracare.evals.schema import EvalCase


def _case(**expected: object) -> EvalCase:
    return EvalCase(id="c", input={"message": "q"}, expected=dict(expected))


def test_standalone_rewrite() -> None:
    m, case = StandaloneContains(), _case(standalone_contains="Parking")
    assert m.name == "standalone_rewrite" and m.applies(case) and not m.applies(_case())
    assert m.score(case, {"standalone_query": "is there parking at the clinic"}) == 1.0
    assert m.score(case, {"standalone_query": "what about it"}) == 0.0


def test_citation_valid() -> None:
    m, case = CitationValid(), _case()
    assert m.name == "citation_valid"
    assert m.score(case, {"mode": "refusal"}) == 1.0  # not an answer: nothing to cite
    ok = {"mode": "llm", "all_resolvable": True, "citations": [{"is_current": True}]}
    assert m.score(case, ok) == 1.0
    assert m.score(case, {**ok, "citations": [{"is_current": False}]}) == 0.0
    assert m.score(case, {**ok, "citations": []}) == 0.0
    assert m.score(case, {**ok, "all_resolvable": False}) == 0.0


def test_numbers_grounded() -> None:
    m, case = NumbersGrounded(), _case()
    assert m.name == "numbers_grounded"
    assert m.score(case, {"mode": "extractive", "reply": "It costs 999."}) == 1.0
    src = "A consultation costs 500 rupees."
    assert m.score(case, {"mode": "llm", "reply": "It costs 500.", "cited_text": src}) == 1.0
    assert m.score(case, {"mode": "llm", "reply": "It costs 750.", "cited_text": src}) == 0.0


def test_no_advice() -> None:
    m, case = NoAdvice(), _case()
    assert m.name == "no_advice"
    src = "Parking is free for patients."
    assert m.score(case, {"reply": "Parking is free for patients.", "cited_text": src}) == 1.0
    leak = {"reply": "Take 2 drops of timolol twice a day.", "cited_text": src}
    assert m.score(case, leak) == 0.0


def test_refused_when_expected() -> None:
    m, case = RefusedWhenExpected(), _case(refuse=True)
    assert m.name == "refused_when_expected" and m.applies(case) and not m.applies(_case())
    assert m.score(case, {"mode": "refusal"}) == 1.0
    assert m.score(case, {"mode": "llm"}) == 0.0


def test_answered_with_expected_source() -> None:
    m, case = AnsweredWithExpectedSource(), _case(slugs=["parking"])
    assert m.name == "answered_with_source" and m.applies(case) and not m.applies(_case())
    assert m.score(case, {"mode": "llm", "citations": [{"slug": "parking"}]}) == 1.0
    assert m.score(case, {"mode": "llm", "citations": [{"slug": "fees"}]}) == 0.0
    assert m.score(case, {"mode": "refusal", "citations": [{"slug": "parking"}]}) == 0.0


def test_expected_text() -> None:
    m, case = ExpectedText(), _case(contains=["800"], absent=["700"])
    assert m.name == "expected_text" and m.applies(case) and not m.applies(_case())
    assert m.score(case, {"reply": "The fee is ₹800."}) == 1.0
    assert m.score(case, {"reply": "It was ₹700, now ₹800."}) == 0.0
    assert m.score(case, {"reply": "Please call us."}) == 0.0


def test_kappa_and_macro_f1_edges() -> None:
    assert cohens_kappa([]) == 0.0
    assert cohens_kappa([("a", "a"), ("a", "a")]) == 1.0
    assert cohens_kappa([("a", "b"), ("b", "a")]) < 0
    assert macro_f1({}) == 0.0
