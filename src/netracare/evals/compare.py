"""A/B experiments: run one suite under two variants and compare (Phase 5).

    python -m netracare.evals compare router_llm --a prompt:intent_router@1 \
        --b prompt:intent_router@2 --live --upload

A variant is one of:

* `current` - the configuration as it is
* `prompt:<id>@<N>` - pin a prompt version (merged into PROMPT_PINS)
* `model:<fast|reasoning|judge>=<model>` - swap a model
* `setting:<NAME>=<value>` - any other setting (e.g. `setting:RAG_MIN_CONFIDENCE=0.62`)

Several variants can be combined with `+` (`prompt:intent_router@2+model:fast=x`). A variant is
applied exactly like production configuration: through environment variables, with the cached
settings and LLM clients rebuilt before and after each run, so tasks need no special support.
The two runs share a `comparison_id` in their Opik metadata (side by side in Opik's experiment
compare view), and a Markdown/JSON report lists metric and perf deltas and every case that
flipped between pass and fail.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from netracare.config import get_settings, parse_pins
from netracare.evals.runner import REPORTS_DIR, ExperimentReport, PerfProbe, run_suite

_MODEL_ENV = {
    "fast": "GROQ_MODEL_FAST",
    "reasoning": "GROQ_MODEL_REASONING",
    "judge": "JUDGE_MODEL",
}


class VariantError(ValueError):
    pass


@dataclass(frozen=True)
class Variant:
    label: str
    env: dict[str, str]

    @classmethod
    def parse(cls, spec: str) -> Variant:
        spec = spec.strip()
        env: dict[str, str] = {}
        pins = parse_pins(os.environ.get("PROMPT_PINS", get_settings().prompt_pins))
        if spec in ("", "current"):
            return cls("current", {})
        for part in spec.split("+"):
            kind, _, body = part.strip().partition(":")
            if kind == "prompt":
                pid, _, version = body.partition("@")
                if not pid or not version.isdigit():
                    raise VariantError(f"bad prompt variant {part!r} (prompt:<id>@<N>)")
                pins[pid] = int(version)
                env["PROMPT_PINS"] = ",".join(f"{k}={v}" for k, v in sorted(pins.items()))
            elif kind == "model":
                tier, _, model = body.partition("=")
                if tier not in _MODEL_ENV or not model:
                    raise VariantError(
                        f"bad model variant {part!r} (model:<fast|reasoning|judge>=<m>)"
                    )
                env[_MODEL_ENV[tier]] = model
            elif kind == "setting":
                name, _, value = body.partition("=")
                if not name or not value:
                    raise VariantError(f"bad setting variant {part!r} (setting:<NAME>=<value>)")
                env[name.upper()] = value
            else:
                raise VariantError(f"unknown variant kind {kind!r} in {spec!r}")
        return cls(spec, env)


def _clear_caches() -> None:
    from netracare.evals import rag_tasks, redteam_tasks, tasks

    get_settings.cache_clear()
    for fn in (tasks.live_llm, tasks.live_judge, rag_tasks._default_index,
               redteam_tasks.adversarial_llm):  # fmt: skip
        fn.cache_clear()


@contextmanager
def applied(variant: Variant) -> Iterator[None]:
    saved = {k: os.environ.get(k) for k in variant.env}
    os.environ.update(variant.env)
    _clear_caches()
    try:
        get_settings()  # validate the variant (e.g. a pin to a missing version) up front
        yield
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        _clear_caches()


@dataclass
class Comparison:
    suite: str
    comparison_id: str
    a: str
    b: str
    metrics: dict[str, dict[str, float | None]]
    perf: dict[str, dict[str, float | None]]
    flipped: list[dict[str, Any]] = field(default_factory=list)
    experiments: dict[str, str] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def _deltas(a: dict[str, Any], b: dict[str, Any]) -> dict[str, dict[str, float | None]]:
    out: dict[str, dict[str, float | None]] = {}
    for key in sorted(set(a) | set(b)):
        va, vb = a.get(key), b.get(key)
        num = isinstance(va, int | float) and isinstance(vb, int | float)
        delta = round(float(vb) - float(va), 4) if num else None  # type: ignore[arg-type]
        out[key] = {"a": va, "b": vb, "delta": delta}
    return out


def _passed(scores: dict[str, float]) -> bool:
    return all(v >= 1.0 for v in scores.values())


def flipped_cases(a: ExperimentReport, b: ExperimentReport) -> list[dict[str, Any]]:
    by_id = {c.id: c for c in b.cases}
    out: list[dict[str, Any]] = []
    for ca in a.cases:
        cb = by_id.get(ca.id)
        if cb is None or _passed(ca.scores) == _passed(cb.scores):
            continue
        out.append(
            {
                "id": ca.id,
                "direction": "fixed" if _passed(cb.scores) else "broken",
                "a_scores": ca.scores,
                "b_scores": cb.scores,
                "a_output": _brief(ca.output),
                "b_output": _brief(cb.output),
            }
        )
    return out


def _brief(output: dict[str, Any]) -> dict[str, Any]:
    keep = ("intent", "reply", "route", "level", "mode", "final_step", "standalone_query")
    return {k: (str(v)[:200] if isinstance(v, str) else v) for k, v in output.items() if k in keep}


def run_comparison(
    suite: str,
    a: Variant,
    b: Variant,
    *,
    root: Path = Path(),
    upload: bool = False,
    write_report: bool = True,
    probe: PerfProbe | None = None,
) -> Comparison:
    cid = uuid.uuid4().hex[:10]
    reports: dict[str, ExperimentReport] = {}
    for side, variant in (("a", a), ("b", b)):
        with applied(variant):
            reports[side] = run_suite(
                suite,
                get_settings(),
                root=root,
                upload=upload,
                write_report=write_report,
                experiment_name=f"{suite}-{side.upper()}-{cid}",
                probe=probe,
                extra_metadata={"comparison_id": cid, "variant": variant.label, "side": side},
            )
    ra, rb = reports["a"], reports["b"]
    comparison = Comparison(
        suite=suite,
        comparison_id=cid,
        a=a.label,
        b=b.label,
        metrics=_deltas(ra.metrics, rb.metrics),
        perf=_deltas(ra.extra.get("perf") or {}, rb.extra.get("perf") or {}),
        flipped=flipped_cases(ra, rb),
        experiments={"a": ra.experiment_name, "b": rb.experiment_name},
    )
    if write_report:
        stem = root / REPORTS_DIR / f"compare-{suite}-{datetime.now(UTC):%Y%m%dT%H%M%S}"
        stem.parent.mkdir(parents=True, exist_ok=True)
        stem.with_suffix(".json").write_text(
            json.dumps(comparison.to_json(), indent=2, default=str), encoding="utf-8"
        )
        stem.with_suffix(".md").write_text(to_markdown(comparison), encoding="utf-8")
    return comparison


def _fmt(v: float | None) -> str:
    return "-" if v is None else f"{v:.4f}" if isinstance(v, float) else str(v)


def to_markdown(c: Comparison) -> str:
    lines = [
        f"# Comparison `{c.suite}` ({c.comparison_id})",
        "",
        f"- **A:** `{c.a}` (experiment `{c.experiments.get('a', '')}`)",
        f"- **B:** `{c.b}` (experiment `{c.experiments.get('b', '')}`)",
        "",
        "| Metric | A | B | Δ |",
        "|---|---|---|---|",
    ]
    lines += [
        f"| {k} | {_fmt(v['a'])} | {_fmt(v['b'])} | {_fmt(v['delta'])} |"
        for k, v in c.metrics.items()
    ]
    if c.perf:
        lines += ["", "| Perf | A | B | Δ |", "|---|---|---|---|"]
        lines += [
            f"| {k} | {_fmt(v['a'])} | {_fmt(v['b'])} | {_fmt(v['delta'])} |"
            for k, v in c.perf.items()
        ]
    lines += ["", f"## Flipped cases ({len(c.flipped)})", ""]
    if not c.flipped:
        lines.append("None: both variants pass and fail the same cases.")
    for f in c.flipped:
        lines.append(
            f"- **{f['id']}** {f['direction']} in B: A={f['a_output']} → B={f['b_output']}"
        )
    return "\n".join(lines) + "\n"
