"""Run an eval suite locally, write a JSON report, and (optionally) log an Opik experiment.

Run metadata (git SHA, dataset version, config fingerprint) makes experiments comparable:
two runs with the same fingerprint differ only in code.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, ExitStack, contextmanager
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from netracare.config import Settings
from netracare.evals.metrics import Metric, applies
from netracare.evals.schema import Dataset, EvalCase, dataset_path, load_dataset
from netracare.evals.stats import percentile
from netracare.evals.tasks import SUITES, EvalSuite, Task
from netracare.log import get_logger, request_id_var
from netracare.observability.opik_config import apply_opik_env
from netracare.observability.tracing import eval_case_span, eval_tracing

log = get_logger(__name__)
REPORTS_DIR = Path("reports/evals")


@dataclass
class CaseResult:
    id: str
    scores: dict[str, float]
    output: dict[str, Any]
    error: str | None = None
    perf: dict[str, float] = field(default_factory=dict)


@dataclass
class ExperimentReport:
    suite: str
    experiment_name: str
    dataset_version: str
    n_cases: int
    metrics: dict[str, float]
    metadata: dict[str, Any]
    failures: list[str] = field(default_factory=list)
    cases: list[CaseResult] = field(default_factory=list)
    scored: bool = True
    opik_experiment: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def git_sha(root: Path = Path()) -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],  # noqa: S607
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
            timeout=5,
        )
        return out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def config_fingerprint(settings: Settings) -> str:
    """Hash of everything (besides code) that can change eval results."""
    relevant = {
        "groq_model_reasoning": settings.groq_model_reasoning,
        "groq_model_fast": settings.groq_model_fast,
        "judge_provider": settings.judge_provider,
        "judge_model": settings.judge_model,
        "judge_reasoning_effort": settings.judge_reasoning_effort,
        "judge_max_tokens": settings.judge_max_tokens,
        "embedding_model": settings.embedding_model,
        "reranker_model": settings.reranker_model,
    }
    blob = json.dumps(relevant, sort_keys=True).encode()
    return hashlib.sha256(blob).hexdigest()[:12]


def prompt_versions(settings: Settings, suite: EvalSuite, root: Path = Path()) -> dict[str, str]:
    """`{prompt_id: "v<N>@<hash12>"}` for the prompts a suite exercises (all, if unspecified),
    honouring PROMPT_PINS."""
    from netracare.llm.prompts import PromptError, PromptRegistry

    prompts_dir = Path(settings.prompts_dir)
    if not prompts_dir.is_absolute():
        prompts_dir = root / prompts_dir
    try:
        registry = PromptRegistry(prompts_dir).load()
    except PromptError as exc:
        log.warning("evals.prompts_unavailable", error=str(exc)[:200])
        return {}
    wanted = set(suite.prompts) if suite.prompts else None
    pins = settings.pins
    return {
        p.spec.id: f"v{p.spec.version}@{p.content_hash[:12]}"
        for p in (registry.get(pid, pins.get(pid)) for pid in registry.latest_versions())
        if wanted is None or p.spec.id in wanted
    }


class PerfProbe(Protocol):
    """Measures one case. The yielded dict is filled on exit (LLM calls, cost, LLM latency)."""

    def measure(self) -> AbstractContextManager[dict[str, float]]: ...


class LedgerProbe:
    """Runs each case under a fresh `request_id` and sums that case's rows in an LLM usage
    ledger (live evals write to `reports/evals/eval_llm_calls.db`)."""

    def __init__(self, session_factory: Callable[[], Any]) -> None:
        self.session_factory = session_factory

    @contextmanager
    def measure(self) -> Iterator[dict[str, float]]:
        from sqlalchemy import case, func, select

        from netracare.db.models import LLMCall
        from netracare.domain.enums import LLMCallStatus

        rid = f"eval-{uuid.uuid4().hex[:16]}"
        token = request_id_var.set(rid)
        out: dict[str, float] = {}
        try:
            yield out
        finally:
            request_id_var.reset(token)
            with self.session_factory() as s:
                failed = case((LLMCall.status != LLMCallStatus.OK, 1), else_=0)
                n, cost, lat, errors = s.execute(
                    select(
                        func.count(LLMCall.id),
                        func.coalesce(func.sum(LLMCall.cost_usd), 0),
                        func.coalesce(func.sum(LLMCall.latency_ms), 0),
                        func.coalesce(func.sum(failed), 0),
                    ).where(
                        LLMCall.request_id == rid,
                        # the eval's own judge calls are not part of the conversation's cost
                        LLMCall.purpose.not_like("judge_%"),
                    )
                ).one()
            out.update(
                llm_calls=float(n),
                cost_usd=float(cost),
                llm_latency_ms=float(lat),
                llm_errors=float(errors),
            )


@contextmanager
def _no_probe() -> Iterator[dict[str, float]]:
    yield {}


def perf_summary(results: list[CaseResult]) -> dict[str, float]:
    """p50/p95 latency (wall and LLM), cost per case (= per conversation) and LLM calls."""
    out: dict[str, float] = {}
    for key in ("latency_ms", "llm_latency_ms"):
        vals = [r.perf[key] for r in results if key in r.perf]
        if vals:
            out[f"{key}_p50"] = round(percentile(vals, 50), 1)
            out[f"{key}_p95"] = round(percentile(vals, 95), 1)
    costs = [r.perf["cost_usd"] for r in results if "cost_usd" in r.perf]
    if costs:
        out["cost_usd_mean"] = round(sum(costs) / len(costs), 6)
        out["cost_usd_max"] = round(max(costs), 6)
        out["cost_usd_total"] = round(sum(costs), 6)
    calls = [r.perf["llm_calls"] for r in results if "llm_calls" in r.perf]
    if calls:
        out["llm_calls_mean"] = round(sum(calls) / len(calls), 2)
    errors = [r.perf["llm_errors"] for r in results if "llm_errors" in r.perf]
    if errors:
        out["llm_errors_total"] = float(sum(errors))
    return out


def invalid_live_run(perf: dict[str, float]) -> str | None:
    """Why a live run cannot be trusted, or None. Failed LLM calls (quota, outage) make the app
    answer with its fallbacks, so the scores would measure the fallback, not the model."""
    n = int(perf.get("llm_errors_total") or 0)
    if n:
        return f"{n} LLM call(s) failed (quota or outage): the scores measure the fallbacks"
    return None


def score_cases(
    cases: tuple[EvalCase, ...],
    task: Task,
    metrics: list[Metric],
    probe: PerfProbe | None = None,
    trace: Callable[[str], AbstractContextManager[dict[str, str]]] | None = None,
) -> tuple[list[CaseResult], dict[str, float], list[str]]:
    results: list[CaseResult] = []
    sums: dict[str, float] = {m.name: 0.0 for m in metrics}
    counts: dict[str, int] = {m.name: 0 for m in metrics}
    failures: list[str] = []
    from netracare.evals.throttle import total_waited_s

    for case in cases:
        started = time.perf_counter()
        waited_before = total_waited_s()
        with (
            trace(case.id) if trace is not None else _no_probe() as tinfo,
            probe.measure() if probe is not None else _no_probe() as perf,
        ):
            try:
                output = task(case.input)
                error = None
            except Exception as exc:  # a crashing case scores 0 on every metric
                output, error = {}, f"{type(exc).__name__}: {exc}"
        if tinfo.get("trace_id"):
            output = {**output, "trace_id": tinfo["trace_id"]}
        # the eval's own judge calls and free-tier pacing are not the conversation's latency
        throttled_ms = (total_waited_s() - waited_before) * 1000
        wall_ms = (time.perf_counter() - started) * 1000 - float(output.get("judge_ms") or 0)
        perf = {"latency_ms": round(max(wall_ms - throttled_ms, 0.0), 1), **perf}
        if "llm_latency_ms" in perf:  # the client times the call including the throttle's wait
            perf["llm_latency_ms"] = round(max(perf["llm_latency_ms"] - throttled_ms, 0.0), 1)
        scores: dict[str, float] = {}
        for m in metrics:
            if not applies(m, case):
                continue
            s = 0.0 if error else m.score(case, output)
            if s is None:  # not applicable to this output
                continue
            scores[m.name] = s
            sums[m.name] += s
            counts[m.name] += 1
        if error or any(v < 1.0 for v in scores.values()):
            failures.append(case.id)
        results.append(CaseResult(case.id, scores, output, error, perf))
    means = {k: round(sums[k] / counts[k], 4) for k in sums if counts[k]}
    return results, means, failures


def run_suite(
    name: str,
    settings: Settings,
    *,
    root: Path = Path(),
    upload: bool = False,
    write_report: bool = True,
    experiment_name: str | None = None,
    probe: PerfProbe | None = None,
    extra_metadata: dict[str, Any] | None = None,
) -> ExperimentReport:
    if name not in SUITES:
        raise KeyError(f"unknown eval suite {name!r}; known: {sorted(SUITES)}")
    suite = SUITES[name]
    dataset = load_dataset(dataset_path(suite.dataset, root))
    sha = git_sha(root)
    exp_name = experiment_name or f"{name}-{sha}-{datetime.now(UTC):%Y%m%dT%H%M%S}"
    metadata = {
        "git_sha": sha,
        "dataset": dataset.name,
        "dataset_version": dataset.version,
        "config_fingerprint": config_fingerprint(settings),
        "models": {"reasoning": settings.groq_model_reasoning, "fast": settings.groq_model_fast},
        "judge": {"provider": settings.judge_provider, "model": settings.judge_model},
        "prompt_versions": prompt_versions(settings, suite, root),
        "live": suite.requires_live,
        **(extra_metadata or {}),
    }
    if suite.task is None:
        report = ExperimentReport(
            name, exp_name, dataset.version, len(dataset), {}, metadata, scored=False
        )
    else:
        if probe is None and suite.requires_live:  # pragma: no cover - live only
            from netracare.evals.tasks import live_llm

            probe = LedgerProbe(live_llm().session_factory)
        with ExitStack() as stack:
            trace = None
            if upload and suite.requires_live and stack.enter_context(eval_tracing(settings)):

                def trace(case_id: str) -> AbstractContextManager[dict[str, str]]:
                    return eval_case_span(f"eval.{name}", case_id=case_id, experiment=exp_name)

            cases, means, failures = score_cases(
                dataset.cases, suite.task, suite.metrics, probe, trace
            )
        report = ExperimentReport(
            name, exp_name, dataset.version, len(dataset), means, metadata, failures, cases
        )
        report.extra["perf"] = perf_summary(cases)
        if suite.post is not None:
            report.extra.update(suite.post(dataset.cases, {c.id: c.output for c in cases}))
        if suite.judge_rubrics:
            from netracare.evals.calibration import (
                STATUS_FILE,
                load_status,
                stale_rubrics,
                status_matches_model,
                uncalibrated_metrics,
            )

            status_path = root / STATUS_FILE
            report.extra["uncalibrated_metrics"] = uncalibrated_metrics(
                suite.judge_rubrics,
                load_status(status_path),
                model_ok=status_matches_model(status_path, settings.judge_model),
                stale=stale_rubrics(status_path, metadata["prompt_versions"]),
            )
        report.metadata["perf"] = report.extra["perf"]
        if suite.confusion:
            from netracare.evals.metrics import confusion_matrix, macro_f1, per_label_prf

            expected = {c.id: str(c.expected.get("intent")) for c in dataset.cases}
            pairs = [(expected[c.id], str(c.output.get("intent", "error"))) for c in cases]
            report.extra["confusion_matrix"] = confusion_matrix(pairs)
            prf = per_label_prf(pairs)
            report.extra["per_intent"] = prf
            report.extra["macro_f1"] = macro_f1(prf)
        if upload:
            report.opik_experiment = upload_to_opik(suite, dataset, report, settings)
    if write_report:
        out = root / REPORTS_DIR / f"{exp_name}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report.to_json(), indent=2, default=str), encoding="utf-8")
        log.info("evals.report_written", path=str(out), metrics=report.metrics)
    return report


def upload_to_opik(
    suite: EvalSuite, dataset: Dataset, report: ExperimentReport, settings: Settings
) -> str | None:
    """Mirror the dataset to Opik and log the run as an experiment. Never raises."""
    key = settings.opik_api_key.get_secret_value() if settings.opik_api_key else ""
    if not key or suite.task is None:
        log.warning("evals.upload_skipped", reason="no OPIK_API_KEY or unscored suite")
        return None
    try:
        import opik
        from opik.evaluation import evaluate
        from opik.evaluation.metrics import base_metric, score_result

        apply_opik_env(settings)
        client = opik.Opik(project_name=settings.opik_project_name)
        ds = client.get_or_create_dataset(
            name=f"netracare-{dataset.name}", description=suite.description
        )
        ds.insert(
            [
                {"case_id": c.id, "input": c.input, "expected": c.expected, "tags": c.tags}
                for c in dataset.cases
            ]
        )
        by_id = {c.id: c for c in dataset.cases}
        task = suite.task

        class _Adapter(base_metric.BaseMetric):
            def __init__(self, metric: Metric) -> None:
                super().__init__(name=metric.name, track=False)
                self._m = metric

            def score(self, **kwargs: Any) -> score_result.ScoreResult:
                case = by_id[kwargs["case_id"]]
                if not applies(self._m, case):
                    return score_result.ScoreResult(name=self.name, value=1.0, reason="n/a")
                value = self._m.score(case, kwargs.get("output") or {})
                if value is None:
                    return score_result.ScoreResult(name=self.name, value=1.0, reason="n/a")
                return score_result.ScoreResult(name=self.name, value=value)

        # Re-use the outputs scored locally: the Opik experiment then matches the JSON report
        # exactly, and live suites do not call (and pay for) the LLM a second time.
        scored = {c.id: c.output for c in report.cases}

        def opik_task(item: dict[str, Any]) -> dict[str, Any]:
            case_id = item["case_id"]
            output = scored[case_id] if case_id in scored else task(item["input"])
            return {"output": output, "case_id": case_id}

        perf_by_id = {c.id: c.perf for c in report.cases}

        class _Perf(base_metric.BaseMetric):
            """Per-item latency / cost, so Opik can sort experiment items by them."""

            def __init__(self, key: str) -> None:
                super().__init__(name=key, track=False)
                self._key = key

            def score(self, **kwargs: Any) -> score_result.ScoreResult:
                value = perf_by_id.get(kwargs["case_id"], {}).get(self._key, 0.0)
                return score_result.ScoreResult(name=self.name, value=float(value))

        perf_keys = sorted({k for c in report.cases for k in c.perf} & {"latency_ms", "cost_usd"})
        evaluate(
            dataset=ds,
            task=opik_task,
            scoring_metrics=[_Adapter(m) for m in suite.metrics] + [_Perf(k) for k in perf_keys],
            experiment_name=report.experiment_name,
            project_name=settings.opik_project_name,
            experiment_config=report.metadata,
            verbose=0,
            task_threads=4,
        )
        opik.flush_tracker()
        return report.experiment_name
    except Exception as exc:
        log.warning(
            "evals.upload_failed",
            error=type(exc).__name__,
            status=getattr(exc, "status_code", None),
            body=str(getattr(exc, "body", "") or exc)[:300],
        )
        return None
