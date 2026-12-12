"""Drift (PSI vs the golden router mix) and KB gaps."""

from __future__ import annotations

from datetime import UTC, datetime

from netracare.evals.drift import MIN_TRAFFIC, DriftReport, dataset_mix, psi

SINCE = datetime(2026, 11, 1, tzinfo=UTC)


def test_psi_identical_zero_and_shift() -> None:
    a = {"faq_rag": 50, "booking": 30, "pricing": 20}
    assert psi(a, a) == 0.0
    assert psi({"faq_rag": 10}, {}) is None and psi({}, a) is None
    shifted = psi({"faq_rag": 10, "booking": 80, "pricing": 10}, a)
    assert shifted is not None and shifted > 0.25
    assert psi({"emergency": 5, **a}, a) > 0  # type: ignore[operator]  # unseen label smoothed


def test_report_status_and_markdown() -> None:
    golden = dict(dataset_mix())
    assert sum(golden.values()) >= 100
    small = DriftReport(SINCE, {"booking": 3}, golden, psi({"booking": 3}, golden))
    assert small.status.startswith("too little traffic")
    big = {k: v * 10 for k, v in golden.items()}
    same = DriftReport(
        SINCE, big, golden, psi(big, golden), kb_gaps=[("do you sell lens cases?", 3)]
    )
    assert sum(big.values()) >= MIN_TRAFFIC and same.status == "stable"
    md = same.to_markdown()
    assert "stable" in md and "(3x) do you sell lens cases?" in md and "| booking |" in md
    drifted = {"booking": 500, "faq_rag": 5}
    assert DriftReport(SINCE, drifted, golden, psi(drifted, golden)).status == "drifted"
    assert DriftReport(SINCE, {}, golden, None).status == "no traffic"
    assert "None in this period." in DriftReport(SINCE, {}, golden, None).to_markdown()


def test_dataset_mix_missing(tmp_path) -> None:  # type: ignore[no-untyped-def]
    assert dataset_mix("router_v1", tmp_path) == {}
