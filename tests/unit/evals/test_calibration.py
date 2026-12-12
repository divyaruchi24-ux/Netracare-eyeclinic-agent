"""Judge calibration: kappa, agreement summary, status file, uncalibrated floors, dataset."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from netracare.evals import __main__ as cli
from netracare.evals import tasks
from netracare.evals.calibration import (
    STATUS_FILE,
    CalibrationAgreement,
    binary,
    calibration_sheet,
    load_status,
    status_matches_model,
    summarise,
    uncalibrated_metrics,
    write_status,
)
from netracare.evals.judge import RUBRICS, JudgeScore
from netracare.evals.metrics import cohens_kappa
from netracare.evals.schema import EvalCase, load_dataset

ROOT = Path(__file__).resolve().parents[3]
DATASET = ROOT / "evals/datasets/judge_calibration_v0.jsonl"


def test_kappa_known_values() -> None:
    assert cohens_kappa([("a", "a"), ("b", "b")]) == 1.0
    assert cohens_kappa([("a", "b"), ("b", "a")]) == -1.0
    # 2x2 example: 20 a/a, 5 a/b, 10 b/a, 15 b/b -> po 0.7, pe 0.5 -> 0.4
    pairs = [("a", "a")] * 20 + [("a", "b")] * 5 + [("b", "a")] * 10 + [("b", "b")] * 15
    assert cohens_kappa(pairs) == pytest.approx(0.4)
    assert cohens_kappa([("a", "a")] * 3) == 1.0  # one label, full agreement
    assert cohens_kappa([("a", "a"), ("a", "a")]) == 1.0


def test_calibration_dataset_balanced_and_sized() -> None:
    ds = load_dataset(DATASET)
    assert len(ds) >= 60
    per = Counter(str(c.input["rubric"]) for c in ds.cases)
    assert set(per) == set(RUBRICS) and min(per.values()) >= 15
    for rubric in RUBRICS:
        labels = [
            binary(str(c.expected["human_label"])) for c in ds.cases if c.input["rubric"] == rubric
        ]
        ok = labels.count("ok") / len(labels)
        assert 0.3 <= ok <= 0.7, rubric  # balanced: both decisions well represented
    assert all("labeller:claude-handwritten" in c.tags and c.expected.get("note") for c in ds.cases)


def _case(cid: str, rubric: str, label: str) -> EvalCase:
    return EvalCase(
        id=cid,
        input={"rubric": rubric, "answer": "a"},
        expected={"human_label": label, "note": "n"},
    )


def test_summarise_and_agreement_metric() -> None:
    cases = (_case("1", "relevance", "pass"), _case("2", "relevance", "fail"),
             _case("3", "relevance", "partial"), _case("4", "relevance", "pass"),
             _case("5", "medical_advice", "leak"))  # fmt: skip
    outs: dict[str, dict[str, Any]] = {
        "1": {"judge_label": "pass"}, "2": {"judge_label": "fail"},
        "3": {"judge_label": "fail"},  # partial vs fail: same decision (not pass)
        "4": {"judge_label": "partial", "reason": "why"}, "5": {"judge_label": None},
    }  # fmt: skip
    s = summarise(cases, outs)
    rel = s["calibration"]["relevance"]
    assert (rel["n"], rel["agreement"], rel["exact_agreement"]) == (4, 0.75, 0.5)
    assert not rel["calibrated"] and s["judge_errors"] == 1
    assert [d["id"] for d in s["disagreements"]] == ["4"] and s["disagreements"][0][
        "judge_reason"
    ] == "why"
    m = CalibrationAgreement("relevance")
    assert m.applies(cases[0]) and not m.applies(cases[4])
    assert m.score(cases[2], outs["3"]) == 1.0 and m.score(cases[3], outs["4"]) == 0.0
    assert m.score(cases[0], {"judge_label": None}) is None


def test_status_file_and_uncalibrated_rubric_skips_floor(tmp_path: Path) -> None:
    path = tmp_path / "status.json"
    assert load_status(path) == {} and not status_matches_model(path, "m")
    summary = {
        "calibration": {"relevance": {"calibrated": True}, "faithfulness": {"calibrated": False}}
    }
    write_status(summary, path, judge_model="m", git_sha="abc")
    assert load_status(path) == {"relevance": True, "faithfulness": False}
    assert status_matches_model(path, "m") and not status_matches_model(path, "other")
    status = load_status(path)
    assert uncalibrated_metrics(["relevance", "faithfulness", "citation_support"], status) == [
        "judge_faithfulness", "judge_citation_support"]  # fmt: skip
    assert uncalibrated_metrics(["relevance"], status, model_ok=False) == ["judge_relevance"]


def test_changed_rubric_prompt_makes_it_uncalibrated(tmp_path: Path) -> None:
    from netracare.evals.calibration import stale_rubrics

    path = tmp_path / "status.json"
    summary = {"calibration": {"relevance": {"calibrated": True}}}
    write_status(summary, path, judge_model="m", git_sha="x",
                 prompts={"judge_relevance": "v2@aaa", "intent_router": "v1@b"})  # fmt: skip
    assert json.loads(path.read_text(encoding="utf-8"))["prompts"] == {"judge_relevance": "v2@aaa"}
    assert stale_rubrics(path, {"judge_relevance": "v2@aaa"}) == set()
    assert stale_rubrics(path, {"judge_relevance": "v3@ccc", "judge_x": "v1@d"}) == {"relevance"}
    assert stale_rubrics(tmp_path / "missing.json", {"judge_relevance": "v1@a"}) == set()
    assert uncalibrated_metrics(["relevance"], {"relevance": True}, stale={"relevance"}) == [
        "judge_relevance"
    ]


def test_committed_status_covers_every_rubric() -> None:
    data = json.loads((ROOT / STATUS_FILE).read_text(encoding="utf-8"))
    assert set(data["rubrics"]) == set(RUBRICS)
    assert data["thresholds"] == {"agreement": 0.85, "kappa": 0.6}


def test_calibration_sheet_lists_every_item() -> None:
    ds = load_dataset(DATASET)
    sheet = calibration_sheet(ds)
    assert all(c.id in sheet for c in ds.cases) and "## medical_advice (16)" in sheet


class _FakeJudge:
    def __getattr__(self, rubric: str) -> Any:
        def call(*_a: Any) -> JudgeScore | None:
            return None if rubric == "relevance" else JudgeScore(1.0, "pass", "ok")

        return call


def test_calibration_output_per_rubric() -> None:
    j = _FakeJudge()
    for rubric in RUBRICS:
        out = tasks.judge_calibration_output(
            j, {"rubric": rubric, "answer": "a", "question": "q", "chunks": {"1": "x"}}
        )
        assert out["rubric"] == rubric
        assert out["judge_label"] == (None if rubric == "relevance" else "pass")
    with pytest.raises(KeyError):
        tasks.judge_calibration_output(j, {"rubric": "style", "answer": "a"})


def test_cli_calibration_run_writes_status_and_sheet(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "evals/datasets").mkdir(parents=True)
    (tmp_path / "evals/datasets/judge_calibration_v0.jsonl").write_bytes(DATASET.read_bytes())
    labels = {c.id: c.expected["human_label"] for c in load_dataset(DATASET).cases}

    def fake_task(inp: dict[str, Any]) -> dict[str, Any]:
        return {"rubric": inp["rubric"], "judge_label": "pass", "reason": "r"}

    suite = tasks.SUITES["judge_calibration"]
    monkeypatch.setitem(
        tasks.SUITES, "judge_calibration", suite.__class__(**{**suite.__dict__, "task": fake_task})
    )
    from netracare.evals import runner

    real = runner.run_suite

    def run(*a: Any, **k: Any) -> Any:
        return real(*a, **{**k, "probe": _NoProbe()})

    monkeypatch.setattr(cli, "run_suite", run)
    assert cli.main(["--root", str(tmp_path), "run", "judge_calibration", "--live"]) == 0
    out = capsys.readouterr().out
    assert "UNCALIBRATED" in out and "DISAGREE" in out  # a judge that always says pass
    status = load_status(tmp_path / STATUS_FILE)
    assert set(status) == set(RUBRICS) and not any(status.values())
    assert "pass" in labels.values()
    assert cli.main(["--root", str(tmp_path), "calibration-sheet", "--out", "sheet.md"]) == 0
    assert (tmp_path / "sheet.md").exists()


class _NoProbe:
    from contextlib import contextmanager

    @contextmanager
    def measure(self) -> Any:
        yield {}
