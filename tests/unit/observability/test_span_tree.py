"""Phase 5: every LLM call and every booking-agent tool call is traced, with ids only."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from netracare.agents.booking.agent import BookingAgent
from netracare.agents.booking.checkpoint import memory_checkpointer
from netracare.observability.tracing import set_backend
from tests.llm_helpers import RecordingBackend, answer_json, route_json
from tests.unit.services.test_chat_agent import service
from tests.unit.services.test_chat_service import Env
from tests.unit.services.test_chat_service import env as env


@pytest.fixture
def backend() -> Iterator[RecordingBackend]:
    b = RecordingBackend()
    set_backend(b)
    yield b
    set_backend(None)


def _in_order(names: list[str], expected: list[str]) -> bool:
    it = iter(names)
    return all(any(n == want for n in it) for want in expected)


def test_chat_and_booking_turn_span_tree(env: Env, backend: RecordingBackend) -> None:
    env.script.router.append(route_json("faq_rag", "Is there parking at the clinic?"))
    env.script.answer.append(answer_json("Basement parking is available [1].", [1]))
    env.script.router.append(route_json("booking", "book with Dr Kavya Nair next friday"))
    svc = service(env, BookingAgent(memory_checkpointer()))
    me = env.patient("P010")
    chat, _ = svc.create_session(me)
    svc.post_message(chat.id, "is there parking?", actor=me)
    svc.post_message(chat.id, "book with Dr Kavya Nair next friday morning", actor=me)
    svc.post_message(chat.id, "1", actor=me)
    svc.post_message(chat.id, "yes", actor=me)
    names = [s["name"] for s in backend.spans]
    assert _in_order(names, ["chat.turn", "llm.chat_router", "rag.retrieve", "llm.chat_answer"])
    assert _in_order(
        names,
        ["chat.turn", "llm.chat_router", "agent.turn", "agent.tool.get_availability",
         "chat.turn", "agent.turn", "agent.tool.book_appointment", "booking.book"],
    )  # fmt: skip
    llm_spans = [s for s in backend.spans if s["type"] == "llm"]
    assert llm_spans and all(s["name"].startswith("llm.") for s in llm_spans)


def test_tool_span_has_no_free_text(env: Env, backend: RecordingBackend) -> None:
    env.script.router.append(route_json("booking", "book"))
    svc = service(env, BookingAgent(memory_checkpointer()))
    me = env.patient("P010")
    chat, _ = svc.create_session(me)
    svc.post_message(chat.id, "book with Dr Kavya Nair next friday morning", actor=me)
    svc.post_message(chat.id, "1", actor=me)
    svc.post_message(chat.id, "yes", actor=me)
    tools = [s for s in backend.spans if s["name"].startswith("agent.tool.")]
    assert {"agent.tool.get_availability", "agent.tool.book_appointment"} <= {
        t["name"] for t in tools
    }
    book = next(t for t in tools if t["name"] == "agent.tool.book_appointment")
    assert book["input"]["write"] is True and "slot_ids_count" in book["input"]
    assert "reason" not in book["input"] and "Kavya" not in str(book["input"])
    assert book["output"]["ok"] is True and book["output"]["error"] is None


def test_judge_call_has_llm_span(backend: RecordingBackend, tmp_path) -> None:  # type: ignore[no-untyped-def]
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from netracare.db.base import Base
    from netracare.evals.judge import JudgeClient
    from netracare.llm.client import LLMClient
    from netracare.llm.pricing import Pricing
    from netracare.llm.prompts import PromptRegistry
    from netracare.llm.providers import FakeProvider
    from tests.conftest import ROOT
    from tests.helpers import MutableClock
    from tests.llm_helpers import resp
    from tests.unit.llm.conftest import llm_test_settings

    engine = create_engine(f"sqlite:///{(tmp_path / 'l.db').as_posix()}")
    Base.metadata.create_all(engine)
    llm = LLMClient(
        settings=llm_test_settings(),
        clock=MutableClock(datetime(2026, 11, 10, 9, 0, tzinfo=ZoneInfo("Asia/Kolkata"))),
        provider=FakeProvider([resp({"reason": "ok", "verdict": "pass"})]),
        registry=PromptRegistry(ROOT / "prompts").load(),
        pricing=Pricing.load(ROOT / "config" / "model_pricing.yaml"),
        session_factory=sessionmaker(bind=engine),
        sleep=lambda _s: None,
    )
    JudgeClient(llm, None, min_interval_s=0).relevance("q", "a")
    (span,) = [s for s in backend.spans if s["type"] == "llm"]
    assert span["name"] == "llm.judge_relevance"
