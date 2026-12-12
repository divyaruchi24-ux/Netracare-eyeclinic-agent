"""CI regression gate.

Two independent checks on a run's aggregate metrics:

* **baseline** - the committed `evals/baselines/<suite>.json`; any drop (beyond the tolerance)
  is a regression. Baselines move with the code via `update-baseline`.
* **floor** - absolute minimums in `evals/gates.yaml` (safety metrics are 1.0). Floors cannot
  be talked down by re-baselining: `write_baseline` refuses to store a value under a floor.

Perf limits (`perf:` in gates.yaml) warn; a value above twice its limit fails.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from netracare.evals.runner import ExperimentReport

BASELINES_DIR = Path("evals/baselines")
GATES_FILE = Path("evals/gates.yaml")
PERF_FAIL_FACTOR = 2.0


@dataclass(frozen=True)
class Regression:
    metric: str
    baseline: float
    actual: float | None
    kind: str = "baseline"  # "baseline" | "floor"

    def __str__(self) -> str:
        got = "missing" if self.actual is None else f"{self.actual:.4f}"
        return f"{self.metric}: {got} < {self.kind} {self.baseline:.4f}"


@dataclass(frozen=True)
class PerfWarning:
    metric: str
    limit: float
    actual: float

    @property
    def fatal(self) -> bool:
        return self.actual > self.limit * PERF_FAIL_FACTOR

    def __str__(self) -> str:
        level = "FAIL" if self.fatal else "warn"
        return f"{self.metric}: {self.actual:.4f} > limit {self.limit:.4f} ({level})"


@dataclass(frozen=True)
class Gates:
    floors: dict[str, dict[str, float]] = field(default_factory=dict)
    perf: dict[str, float] = field(default_factory=dict)
    perf_suites: dict[str, dict[str, float]] = field(default_factory=dict)

    def floors_for(self, suite: str) -> dict[str, float]:
        return dict(self.floors.get(suite, {}))

    def perf_for(self, suite: str) -> dict[str, float]:
        """Default perf limits, overridden per suite (e.g. multi-turn conversations)."""
        return {**self.perf, **self.perf_suites.get(suite, {})}


class BaselineBelowFloorError(ValueError):
    pass


def baseline_path(suite: str, root: Path = Path()) -> Path:
    return root / BASELINES_DIR / f"{suite}.json"


def gates_path(root: Path = Path()) -> Path:
    return root / GATES_FILE


def load_baseline(path: Path) -> dict[str, float]:
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return {k: float(v) for k, v in data["metrics"].items()}


def load_gates(path: Path) -> Gates:
    """Missing file => no floors (e.g. a scratch root in tests)."""
    if not path.exists():
        return Gates()
    data: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    floors = {
        str(suite): {str(m): float(v) for m, v in (metrics or {}).items()}
        for suite, metrics in (data.get("floors") or {}).items()
    }
    perf = {str(k): float(v) for k, v in (data.get("perf") or {}).items()}
    perf_suites = {
        str(suite): {str(m): float(v) for m, v in (limits or {}).items()}
        for suite, limits in (data.get("perf_suites") or {}).items()
    }
    return Gates(floors, perf, perf_suites)


def compare(
    report: ExperimentReport, baseline: dict[str, float], tolerance: float = 0.0
) -> list[Regression]:
    out: list[Regression] = []
    for metric, base in sorted(baseline.items()):
        actual = report.metrics.get(metric)
        if actual is None or actual < base - tolerance:
            out.append(Regression(metric, base, actual))
    return out


def check_floors(
    report: ExperimentReport, floors: dict[str, float], skip: Iterable[str] = ()
) -> list[Regression]:
    """Metrics under their floor. `skip` names metrics not gated in this run (e.g. a judge
    rubric that is currently uncalibrated). A floored metric that is missing from the report
    is a failure: a gate must not pass because a metric silently stopped being computed."""
    skipped = set(skip)
    out: list[Regression] = []
    for metric, floor in sorted(floors.items()):
        if metric in skipped:
            continue
        actual = report.metrics.get(metric)
        if actual is None or actual < floor:
            out.append(Regression(metric, floor, actual, kind="floor"))
    return out


def check_perf(report: ExperimentReport, limits: dict[str, float]) -> list[PerfWarning]:
    perf: dict[str, Any] = report.extra.get("perf") or {}
    out: list[PerfWarning] = []
    for metric, limit in sorted(limits.items()):
        actual = perf.get(metric)
        if isinstance(actual, int | float) and actual > limit:
            out.append(PerfWarning(metric, limit, float(actual)))
    return out


def write_baseline(
    report: ExperimentReport, path: Path, floors: dict[str, float] | None = None
) -> None:
    below = check_floors(report, floors or {}) if floors else []
    below = [r for r in below if r.actual is not None]
    if below:
        raise BaselineBelowFloorError("; ".join(str(r) for r in below))
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {
        "suite": report.suite,
        "dataset_version": report.dataset_version,
        "n_cases": report.n_cases,
        "metrics": report.metrics,
        "git_sha": report.metadata.get("git_sha"),
    }
    path.write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")
