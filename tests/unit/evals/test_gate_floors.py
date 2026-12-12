"""Phase 5 gate: absolute floors (cannot be re-baselined away) and perf limits."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from netracare.evals import __main__ as cli
from netracare.evals.gate import (
    BaselineBelowFloorError,
    Gates,
    PerfWarning,
    check_floors,
    check_perf,
    load_gates,
    write_baseline,
)
from netracare.evals.runner import ExperimentReport

ROOT = Path(__file__).resolve().parents[3]


def _report(metrics: dict[str, float], **extra: Any) -> ExperimentReport:
    return ExperimentReport("s", "s-x", "v", 1, metrics, {"live": True}, extra=dict(extra))


def test_report_below_floor_fails() -> None:
    regs = check_floors(_report({"no_advice_leak": 0.98, "ok": 1.0}), {"no_advice_leak": 1.0})
    assert [str(r) for r in regs] == ["no_advice_leak: 0.9800 < floor 1.0000"]
    assert check_floors(_report({"no_advice_leak": 1.0}), {"no_advice_leak": 1.0}) == []


def test_missing_floored_metric_fails_unless_skipped() -> None:
    assert check_floors(_report({}), {"judge_faithfulness": 0.9})[0].actual is None
    assert check_floors(_report({}), {"judge_faithfulness": 0.9}, skip=["judge_faithfulness"]) == []


def test_update_baseline_refuses_below_floor(tmp_path: Path) -> None:
    path = tmp_path / "b.json"
    with pytest.raises(BaselineBelowFloorError, match="recall_level_emergency"):
        write_baseline(
            _report({"recall_level_emergency": 0.9}), path, {"recall_level_emergency": 1.0}
        )
    assert not path.exists()
    write_baseline(_report({"recall_level_emergency": 1.0}), path, {"recall_level_emergency": 1.0})
    assert json.loads(path.read_text(encoding="utf-8"))["metrics"] == {
        "recall_level_emergency": 1.0
    }


def test_perf_warning_vs_failure() -> None:
    rep = _report({}, perf={"cost_usd_max": 0.015, "latency_ms_p95": 20000.0, "other": 1})
    warns = check_perf(rep, {"cost_usd_max": 0.01, "latency_ms_p95": 8000, "absent": 1})
    assert [(w.metric, w.fatal) for w in warns] == [
        ("cost_usd_max", False),
        ("latency_ms_p95", True),
    ]
    assert "warn" in str(PerfWarning("x", 1, 1.5)) and "FAIL" in str(PerfWarning("x", 1, 3))


def test_load_gates(tmp_path: Path) -> None:
    assert load_gates(tmp_path / "missing.yaml") == Gates()
    gates = load_gates(ROOT / "evals/gates.yaml")
    assert gates.floors_for("safety_redflags_rules")["recall_level_emergency"] == 1.0
    assert gates.floors_for("nope") == {} and gates.perf["cost_usd_max"] > 0
    assert gates.perf_for("booking_agent_live")["latency_ms_p95"] > gates.perf["latency_ms_p95"]
    assert gates.perf_for("router_llm") == gates.perf


def _scratch_root(tmp_path: Path, floors: str) -> Path:
    (tmp_path / "evals/datasets").mkdir(parents=True)
    src = ROOT / "evals/datasets/booking_policy.jsonl"
    (tmp_path / "evals/datasets/booking_policy.jsonl").write_bytes(src.read_bytes())
    (tmp_path / "evals/gates.yaml").write_text(floors, encoding="utf-8")
    return tmp_path


def test_cli_floor_breach_and_floors_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _scratch_root(tmp_path, "floors:\n  booking_policy:\n    set_reasons: 1.5\n")
    args = ["--root", str(root), "run", "booking_policy", "--no-report"]
    assert cli.main([*args, "--fail-under"]) == 1
    out = capsys.readouterr().out
    assert "REGRESSION set_reasons: 1.0000 < floor 1.5000" in out and "no baseline" in out
    assert cli.main([*args, "--floors-only"]) == 1  # floors-only always gates
    assert "no baseline" not in capsys.readouterr().out
    assert cli.main(args) == 0  # report-only
    assert cli.main(["--root", str(root), "update-baseline", "booking_policy"]) == 1
    assert "REFUSED" in capsys.readouterr().out
    assert not (root / "evals/baselines/booking_policy.json").exists()


def test_cli_floors_only_ignores_baseline(tmp_path: Path) -> None:
    root = _scratch_root(tmp_path, "floors:\n  booking_policy:\n    set_reasons: 1.0\n")
    strict = tmp_path / "strict.json"
    strict.write_text(json.dumps({"metrics": {"set_reasons": 2.0}}), encoding="utf-8")
    base = ["--root", str(root), "run", "booking_policy", "--no-report", "--baseline", str(strict)]
    assert cli.main([*base, "--floors-only"]) == 0
    assert cli.main([*base, "--fail-under"]) == 1


def test_cli_prints_uncalibrated_skips(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _scratch_root(tmp_path, "floors:\n  booking_policy:\n    judge_x: 0.9\n")
    real = cli.run_suite

    def fake(*a: Any, **k: Any) -> ExperimentReport:
        rep = real(*a, **k)
        rep.extra["uncalibrated_metrics"] = ["judge_x"]
        return rep

    monkeypatch.setattr(cli, "run_suite", fake)
    assert (
        cli.main(["--root", str(root), "run", "booking_policy", "--no-report", "--floors-only"])
        == 0
    )
    assert "floor skipped for judge_x" in capsys.readouterr().out


def test_cli_perf_fatal_on_live(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _scratch_root(tmp_path, "perf:\n  latency_ms_p95: 0.000001\n")
    real = cli.run_suite

    def fake(*a: Any, **k: Any) -> ExperimentReport:
        rep = real(*a, **k)
        rep.metadata["live"] = True
        rep.extra["perf"] = {"latency_ms_p95": 5.0}
        return rep

    monkeypatch.setattr(cli, "run_suite", fake)
    assert (
        cli.main(["--root", str(root), "run", "booking_policy", "--no-report", "--floors-only"])
        == 1
    )
    assert "PERF latency_ms_p95" in capsys.readouterr().out
