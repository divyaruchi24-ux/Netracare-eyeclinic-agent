"""PROMPT_PINS: production pins a prompt version; newer versions can be evaluated first.
Also the `judge` tier (JUDGE_* settings)."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy.orm import Session, sessionmaker

from netracare.config import parse_pins
from netracare.evals.runner import prompt_versions
from netracare.evals.tasks import SUITES
from netracare.llm.client import LLMClient
from netracare.llm.pricing import Pricing
from netracare.llm.prompts import PromptError, PromptRegistry
from netracare.llm.providers import FakeProvider
from tests.helpers import MutableClock
from tests.llm_helpers import resp
from tests.unit.llm.conftest import llm_test_settings, write_prompt


def _body(pid: str, version: int, tier: str = "fast") -> str:
    return (
        f"id: {pid}\nversion: {version}\ntier: {tier}\nsystem: v{version} system\n"
        "user: '{text}'\ninput_variables: [text]\n"
    )


@pytest.fixture
def prompts(tmp_path: Path) -> Path:
    for v in (1, 2):
        write_prompt(tmp_path, "greet", v, _body("greet", v))
    write_prompt(tmp_path, "grade", 1, _body("grade", 1, tier="judge"))
    return tmp_path


def _client(
    prompts: Path, factory: sessionmaker[Session], clock: MutableClock, pricing: Pricing,
    fake: FakeProvider, **settings: object,
) -> LLMClient:  # fmt: skip
    return LLMClient(
        settings=llm_test_settings(**settings),
        clock=clock,
        provider=fake,
        registry=PromptRegistry(prompts).load(),
        pricing=pricing,
        session_factory=factory,
        sleep=lambda _s: None,
    )


def test_parse_pins() -> None:
    assert parse_pins(" a=1, b_x=12 ,") == {"a": 1, "b_x": 12}
    assert parse_pins("") == {}
    for bad in ("a", "a=", "=1", "a=0", "a=x"):
        with pytest.raises(ValueError, match="prompt_id=N"):
            parse_pins(bad)
    with pytest.raises(ValidationError):
        llm_test_settings(prompt_pins="nope")


def test_pin_selects_old_version(
    prompts: Path, factory: sessionmaker[Session], llm_clock: MutableClock, pricing: Pricing
) -> None:
    fake = FakeProvider([resp("hi"), resp("hi"), resp("hi")])
    latest = _client(prompts, factory, llm_clock, pricing, fake)
    assert latest.generate("greet", {"text": "x"}, purpose="t").prompt_version == 2
    pinned = _client(prompts, factory, llm_clock, pricing, fake, prompt_pins="greet=1")
    assert pinned.generate("greet", {"text": "x"}, purpose="t").prompt_version == 1
    assert "v1 system" in fake.requests[1].messages[0].content
    # an explicit version still wins over the pin
    assert pinned.generate("greet", {"text": "x"}, purpose="t", version=2).prompt_version == 2


def test_unknown_pin_fails_at_load(
    prompts: Path, factory: sessionmaker[Session], llm_clock: MutableClock, pricing: Pricing
) -> None:
    with pytest.raises(PromptError, match="unknown version greet v9"):
        _client(prompts, factory, llm_clock, pricing, FakeProvider(), prompt_pins="greet=9")


def test_with_overrides_does_not_mutate(
    prompts: Path, factory: sessionmaker[Session], llm_clock: MutableClock, pricing: Pricing
) -> None:
    fake = FakeProvider([resp("a"), resp("b")])
    base = _client(prompts, factory, llm_clock, pricing, fake)
    b = base.with_overrides(prompt_pins="greet=1", groq_model_fast="other-model")
    assert b.generate("greet", {"text": "x"}, purpose="t").prompt_version == 1
    assert fake.requests[0].model == "other-model"
    assert (
        base.settings.prompt_pins == ""
        and base.generate("greet", {"text": "x"}, purpose="t").prompt_version == 2
    )
    assert fake.requests[1].model == base.settings.groq_model_fast


def test_judge_tier_uses_judge_settings(
    prompts: Path, factory: sessionmaker[Session], llm_clock: MutableClock, pricing: Pricing
) -> None:
    fake = FakeProvider([resp("ok")])
    c = _client(prompts, factory, llm_clock, pricing, fake, judge_model="qwen/qwen3.8-27b",
                judge_reasoning_effort="none", judge_max_tokens=700)  # fmt: skip
    c.generate("grade", {"text": "x"}, purpose="judge_x")
    req = fake.requests[0]
    assert (req.model, req.reasoning_effort, req.max_tokens) == ("qwen/qwen3.8-27b", "none", 700)
    assert req.timeout_s == c.settings.llm_timeout_reasoning_s


def test_metadata_reflects_pins() -> None:
    root = Path(__file__).resolve().parents[3]
    suite = SUITES["router_llm"]
    plain = prompt_versions(llm_test_settings(), suite, root)
    pinned = prompt_versions(llm_test_settings(prompt_pins="intent_router=1"), suite, root)
    assert pinned["intent_router"].startswith("v1@")
    assert set(plain) == set(pinned)
