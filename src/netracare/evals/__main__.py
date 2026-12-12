"""CLI: `python -m netracare.evals {list,run,update-baseline} ...`

Exit codes: 0 ok; 1 a regression (below the baseline or a floor in evals/gates.yaml, with
--fail-under; a floor breach always fails with --floors-only), a fatal perf limit, or a refused
baseline; 2 usage/data error.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from netracare.config import get_settings
from netracare.evals.calibration import STATUS_FILE, calibration_sheet, write_status
from netracare.evals.gate import (
    BaselineBelowFloorError,
    Regression,
    baseline_path,
    check_floors,
    check_perf,
    compare,
    gates_path,
    load_baseline,
    load_gates,
    write_baseline,
)
from netracare.evals.runner import invalid_live_run, run_suite
from netracare.evals.schema import DatasetError, dataset_path, load_dataset
from netracare.evals.tasks import SUITES


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m netracare.evals")
    p.add_argument("--root", type=Path, default=Path(), help="repository root")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="list eval suites")
    run = sub.add_parser("run", help="run a suite (or 'all')")
    run.add_argument("suite")
    run.add_argument("--baseline", type=Path, default=None)
    run.add_argument("--fail-under", action="store_true", help="exit 1 on any regression")
    run.add_argument(
        "--floors-only",
        action="store_true",
        help="gate on the absolute floors only, not the baseline (live runs; implies failing)",
    )
    run.add_argument("--tolerance", type=float, default=0.0)
    run.add_argument("--upload", action="store_true", help="log an experiment to Opik")
    run.add_argument("--no-report", action="store_true")
    run.add_argument(
        "--live", action="store_true", help="also run suites that call a real LLM (Groq)"
    )
    cmp = sub.add_parser("compare", help="run a suite under two variants and compare")
    cmp.add_argument("suite")
    cmp.add_argument("--a", default="current", help="variant A (default: current config)")
    cmp.add_argument("--b", required=True, help="variant B, e.g. prompt:intent_router@2")
    cmp.add_argument("--upload", action="store_true", help="log both runs to Opik")
    cmp.add_argument("--live", action="store_true", help="allow suites that call a real LLM")
    drift = sub.add_parser("drift", help="intent-mix drift vs the golden set, and KB gaps")
    drift.add_argument("--days", type=int, default=30)
    sheet = sub.add_parser("calibration-sheet", help="write the hand-label review sheet")
    sheet.add_argument("--out", type=Path, default=Path("docs/phase-5/calibration_review.md"))
    upd = sub.add_parser("update-baseline", help="re-run a suite and overwrite its baseline")
    upd.add_argument("suite")
    upd.add_argument("--live", action="store_true")
    return p


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    settings = get_settings()
    root: Path = args.root
    gates = load_gates(gates_path(root))

    if args.cmd == "list":
        for name, suite in SUITES.items():
            state = "live" if suite.requires_live else "scored" if suite.task else "schema-only"
            print(f"{name:24} {state:12} {suite.description}")
        return 0

    if args.cmd == "compare":
        return _compare(args, root)

    if args.cmd == "drift":
        return _drift(args, root, settings)

    if args.cmd == "calibration-sheet":
        ds = load_dataset(dataset_path(SUITES["judge_calibration"].dataset, root))
        out = root / args.out
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(calibration_sheet(ds) + "\n", encoding="utf-8")
        print(f"review sheet written: {out}")
        return 0

    live = bool(getattr(args, "live", False))
    if args.suite == "all":
        names = [n for n, s in SUITES.items() if live or not s.requires_live]
    else:
        names = [args.suite]
    worst = 0
    for name in names:
        selected = SUITES.get(name)
        if selected is not None and selected.requires_live and not live:
            print(f"{name}: skipped (calls a real LLM; re-run with --live)")
            continue
        try:
            report = run_suite(
                name,
                settings,
                root=root,
                upload=getattr(args, "upload", False),
                write_report=not getattr(args, "no_report", False),
            )
        except (KeyError, DatasetError, FileNotFoundError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        if not report.scored:
            print(f"{name}: {report.n_cases} cases, schema OK (not scored yet)")
            continue
        metrics = ", ".join(f"{k}={v:.4f}" for k, v in report.metrics.items())
        print(f"{name}: {report.n_cases} cases | {metrics} | failures={len(report.failures)}")
        for case_id in report.failures[:20]:
            print(f"  FAIL {case_id}")
        if report.opik_experiment:
            print(f"  opik experiment: {report.opik_experiment}")

        if selected is not None and selected.calibration and report.metadata.get("live"):
            for rubric, row in (report.extra.get("calibration") or {}).items():
                state = "calibrated" if row["calibrated"] else "UNCALIBRATED"
                print(
                    f"  {rubric}: agreement={row['agreement']:.3f} kappa={row['kappa']:.3f} "
                    f"(n={row['n']}) {state}"
                )
            for d in report.extra.get("disagreements") or []:
                verdicts = f"human={d['human']} judge={d['judge']}"
                print(f"  DISAGREE {d['id']} {verdicts}: {d['judge_reason']}")
            if not getattr(args, "no_report", False):
                write_status(
                    report.extra,
                    root / STATUS_FILE,
                    judge_model=settings.judge_model,
                    git_sha=str(report.metadata.get("git_sha")),
                    prompts=dict(report.metadata.get("prompt_versions") or {}),
                )
                print(f"  calibration status written: {root / STATUS_FILE}")
        perf = report.extra.get("perf") or {}
        if perf:
            print("  perf " + ", ".join(f"{k}={v}" for k, v in perf.items()))
        invalid = invalid_live_run(perf) if report.metadata.get("live") else None
        if invalid:
            print(f"  INVALID live run: {invalid}")
            if args.fail_under or args.floors_only:
                worst = 1
        floors = gates.floors_for(name)
        skip = skipped_metrics(report)
        if args.cmd == "update-baseline":
            path = baseline_path(name, root)
            try:
                write_baseline(report, path, {k: v for k, v in floors.items() if k not in skip})
            except BaselineBelowFloorError as exc:
                print(f"  REFUSED baseline under a floor: {exc}")
                worst = 1
                continue
            print(f"  baseline written: {path}")
            continue
        regressions: list[Regression] = check_floors(report, floors, skip)
        floors_only = bool(args.floors_only)
        base_file = args.baseline or baseline_path(name, root)
        if not floors_only:
            if base_file.exists():
                regressions += compare(report, load_baseline(base_file), args.tolerance)
            else:
                print(f"  no baseline at {base_file}")
        for metric in sorted(skip & set(floors)):
            print(f"  floor skipped for {metric} (judge rubric uncalibrated)")
        for r in regressions:
            print(f"  REGRESSION {r}")
        if regressions and (args.fail_under or floors_only):
            worst = 1
        perf_gated = selected is None or not selected.calibration  # judge-only runs: no limits
        if report.metadata.get("live") and perf_gated:
            for w in check_perf(report, gates.perf_for(name)):
                print(f"  PERF {w}")
                if w.fatal and (args.fail_under or floors_only):
                    worst = 1
    return worst


def _compare(args: argparse.Namespace, root: Path) -> int:
    from netracare.evals.compare import Variant, VariantError, run_comparison

    suite = SUITES.get(args.suite)
    if suite is None:
        print(f"error: unknown suite {args.suite!r}", file=sys.stderr)
        return 2
    if suite.requires_live and not args.live:
        print(f"{args.suite}: calls a real LLM; re-run with --live")
        return 2
    try:
        a, b = Variant.parse(args.a), Variant.parse(args.b)
        c = run_comparison(args.suite, a, b, root=root, upload=args.upload)
    except (VariantError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"compare {c.suite} [{c.comparison_id}]  A={c.a}  B={c.b}")
    for name, v in c.metrics.items():
        print(f"  {name:32} A={v['a']}  B={v['b']}  delta={v['delta']}")
    fixed = sum(f["direction"] == "fixed" for f in c.flipped)
    print(f"  flipped: {len(c.flipped)} ({fixed} fixed, {len(c.flipped) - fixed} broken in B)")
    for f in c.flipped[:20]:
        print(f"    {f['direction']:6} {f['id']}")
    errors = c.perf.get("llm_errors_total") or {}
    bad = [side for side in ("a", "b") if errors.get(side)]
    for side in bad:
        print(f"  INVALID {side.upper()}: {int(errors[side] or 0)} LLM call(s) failed; re-run")
    return 1 if bad else 0


def _drift(args: argparse.Namespace, root: Path, settings: object) -> int:
    from datetime import UTC, datetime, timedelta

    from netracare.db.session import make_engine, make_session_factory
    from netracare.evals.drift import drift_report
    from netracare.evals.runner import REPORTS_DIR

    url = str(getattr(settings, "database_url", ""))
    since = datetime.now(UTC) - timedelta(days=args.days)
    with make_session_factory(make_engine(url))() as s:
        report = drift_report(s, since, root)
    out = root / REPORTS_DIR / f"drift-{datetime.now(UTC):%Y%m%dT%H%M%S}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report.to_markdown(), encoding="utf-8")
    print(f"drift: PSI={report.psi} ({report.status}); KB gaps={len(report.kb_gaps)}")
    print(f"  report written: {out}")
    return 0


def skipped_metrics(report: object) -> set[str]:
    """Metrics whose floor is not enforced in this run (judge rubrics that are uncalibrated)."""
    extra = getattr(report, "extra", {}) or {}
    return set(extra.get("uncalibrated_metrics") or [])


if __name__ == "__main__":
    raise SystemExit(main())
