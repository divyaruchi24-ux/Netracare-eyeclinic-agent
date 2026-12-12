"""Judge calibration against hand labels (`judge_calibration_v0`).

For each rubric we measure how often the judge agrees with the human label:

* `agreement_<rubric>` (the suite metric): agreement on the decision that matters, pass vs
  not-pass (for `medical_advice`: clean vs leak). `partial` counts as not-pass on both sides.
* exact agreement and Cohen's kappa on the same binary decision (in `extra`), plus the list of
  disagreements with the judge's reason, for a person to review.

A rubric is **calibrated** when binary agreement >= 0.85 and kappa >= 0.6. Only calibrated
rubrics may gate a build: other suites mark the judge metrics of uncalibrated rubrics as
`uncalibrated_metrics`, and their floors are skipped (with a notice). The status is written to
`evals/judge_calibration_status.json` after each live calibration run and committed.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from netracare.evals.metrics import cohens_kappa
from netracare.evals.schema import Dataset, EvalCase

STATUS_FILE = Path("evals/judge_calibration_status.json")
MIN_AGREEMENT = 0.85
MIN_KAPPA = 0.6
_POSITIVE = {"pass", "clean"}


def binary(label: str | None) -> str:
    return "ok" if label in _POSITIVE else "not_ok"


@dataclass(frozen=True)
class CalibrationAgreement:
    """1 if the judge's decision (pass / not-pass) matches the human label for this rubric."""

    rubric: str

    @property
    def name(self) -> str:
        return f"agreement_{self.rubric}"

    def applies(self, case: EvalCase) -> bool:
        return bool(case.input.get("rubric") == self.rubric)

    def score(self, case: EvalCase, output: dict[str, Any]) -> float | None:
        got = output.get("judge_label")
        if got is None:  # judge call failed: excluded, counted in extra.judge_errors
            return None
        return float(binary(str(got)) == binary(str(case.expected["human_label"])))


def summarise(cases: Sequence[EvalCase], outputs: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Per rubric: n, binary agreement, exact agreement, kappa, status; plus disagreements."""
    per: dict[str, dict[str, Any]] = {}
    disagreements: list[dict[str, Any]] = []
    errors = 0
    for case in cases:
        rubric = str(case.input["rubric"])
        human = str(case.expected["human_label"])
        out = outputs.get(case.id, {})
        judge = out.get("judge_label")
        if judge is None:
            errors += 1
            continue
        row = per.setdefault(rubric, {"pairs": [], "exact": 0})
        row["pairs"].append((binary(human), binary(str(judge))))
        row["exact"] += int(human == judge)
        if binary(human) != binary(str(judge)):
            disagreements.append(
                {
                    "id": case.id,
                    "rubric": rubric,
                    "human": human,
                    "judge": judge,
                    "judge_reason": out.get("reason", ""),
                    "note": case.expected.get("note", ""),
                }
            )
    rubrics: dict[str, dict[str, Any]] = {}
    for rubric, row in sorted(per.items()):
        pairs = row["pairs"]
        agreement = sum(1 for a, b in pairs if a == b) / len(pairs)
        kappa = cohens_kappa(pairs)
        rubrics[rubric] = {
            "n": len(pairs),
            "agreement": round(agreement, 4),
            "exact_agreement": round(row["exact"] / len(pairs), 4),
            "kappa": kappa,
            "calibrated": agreement >= MIN_AGREEMENT and kappa >= MIN_KAPPA,
        }
    return {"calibration": rubrics, "disagreements": disagreements, "judge_errors": errors}


def write_status(
    summary: dict[str, Any],
    path: Path,
    *,
    judge_model: str,
    git_sha: str,
    prompts: dict[str, str] | None = None,
) -> None:
    body = {
        "judge_model": judge_model,
        "git_sha": git_sha,
        "prompts": {k: v for k, v in (prompts or {}).items() if k.startswith("judge_")},
        "thresholds": {"agreement": MIN_AGREEMENT, "kappa": MIN_KAPPA},
        "rubrics": summary["calibration"],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")


def load_status(path: Path) -> dict[str, bool]:
    """`{rubric: calibrated}`. Missing file or rubric => uncalibrated."""
    if not path.exists():
        return {}
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return {r: bool(v.get("calibrated")) for r, v in (data.get("rubrics") or {}).items()}


def status_matches_model(path: Path, judge_model: str) -> bool:
    if not path.exists():
        return False
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return bool(data.get("judge_model") == judge_model)


def stale_rubrics(path: Path, current_prompts: dict[str, str]) -> set[str]:
    """Rubrics whose judge prompt changed since calibration (version or content hash)."""
    if not path.exists():
        return set()
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    recorded: dict[str, str] = data.get("prompts") or {}
    return {
        pid.removeprefix("judge_")
        for pid, ref in current_prompts.items()
        if pid.startswith("judge_") and recorded.get(pid) not in (None, ref)
    }


def uncalibrated_metrics(
    rubrics: Sequence[str],
    status: dict[str, bool],
    *,
    model_ok: bool = True,
    stale: set[str] | frozenset[str] = frozenset(),
) -> list[str]:
    """Judge metric names whose floors must not gate this run. A status written for another
    judge model, or for an older version of a rubric's prompt, does not count: both require
    re-calibration."""
    return [f"judge_{r}" for r in rubrics if not (model_ok and status.get(r, False)) or r in stale]


def calibration_sheet(dataset: Dataset) -> str:
    """A Markdown review sheet of every hand label, grouped by rubric (Q1: the user reviews)."""
    lines = [
        "# Judge calibration: hand labels for review",
        "",
        f"Dataset `{dataset.name}` (version `{dataset.version}`, {len(dataset)} items). "
        "Labels were written by hand from the rubric text in `prompts/judge_*/v1.yaml` "
        "before any judge run. To change a label, edit `expected.human_label` in "
        f"`evals/datasets/{dataset.name}.jsonl` and re-run "
        "`python -m netracare.evals run judge_calibration --live`.",
        "",
    ]
    by_rubric: dict[str, list[EvalCase]] = {}
    for case in dataset.cases:
        by_rubric.setdefault(str(case.input["rubric"]), []).append(case)
    for rubric, cases in sorted(by_rubric.items()):
        lines += [f"## {rubric} ({len(cases)})", "", "| id | label | question | answer | why |"]
        lines.append("|---|---|---|---|---|")
        for c in cases:
            q = str(c.input.get("question", "")).replace("|", "/")
            a = str(c.input.get("answer", "")).replace("|", "/").replace("\n", " ")
            note = str(c.expected.get("note", "")).replace("|", "/")
            lines.append(f"| {c.id} | **{c.expected['human_label']}** | {q} | {a} | {note} |")
        lines.append("")
    return "\n".join(lines)
