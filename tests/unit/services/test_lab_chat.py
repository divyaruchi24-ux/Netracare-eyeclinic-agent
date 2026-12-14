"""Lab questions in the patient chat: rules + templates, explicit yes for pickups, never values."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from netracare.agents.router_rules import layer1
from netracare.db.models import ChatSession, LabOrder, User
from netracare.db.session import make_session_factory
from netracare.domain.clock import FixedClock
from netracare.domain.enums import ChatIntent, LabOrderStatus
from netracare.labs.chat import _choice
from netracare.mcp.lab_client import McpLabClient
from netracare.mcp.lab_server import CLINIC_CLIENT, build_lab_server
from netracare.mcp.lab_store import lab_engine, lab_sessions, seed_lab
from netracare.rag.embeddings import HashingEmbedder
from netracare.rag.retriever import RetrievalIndex
from netracare.security.actors import load_current_user
from netracare.services.chat_service import ChatService
from tests.fixtures_api import make_settings, patient_email
from tests.fixtures_rag import hashing_store_from_db

NOW = datetime(2026, 11, 10, 3, 30, tzinfo=UTC)
VALUES = ("8.9", "142", "fine", "high", "normal")


@pytest.mark.parametrize(
    ("text", "intent", "reason"),
    [
        ("is my lab report ready?", ChatIntent.LAB_STATUS, "lab_status"),
        ("has my blood test result come back", ChatIntent.LAB_STATUS, "lab_status"),
        ("status of my thyroid test", ChatIntent.LAB_STATUS, "lab_status"),
        ("mera report kab aayega", ChatIntent.LAB_STATUS, "lab_status"),
        ("can you schedule a sample pickup", ChatIntent.LAB_STATUS, "lab_pickup"),
        ("I want home collection for my blood sample", ChatIntent.LAB_STATUS, "lab_pickup"),
        ("my report says hba1c 8.9 is that bad", ChatIntent.MEDICAL_QUESTION, "lab_report"),
        ("is my lab report normal?", ChatIntent.MEDICAL_QUESTION, "lab_report"),
        ("my report is ready and I suddenly lost vision", ChatIntent.EMERGENCY, None),
        ("how much does a lab test cost", None, "defer"),
        ("do you do blood tests", None, "defer"),
    ],
)
def test_rules(text: str, intent: ChatIntent | None, reason: str | None) -> None:
    d = layer1(text)
    assert d.intent == intent, (text, d)
    if reason and intent is not ChatIntent.EMERGENCY:
        assert d.reason == reason


def test_choice_parsing() -> None:
    assert _choice("2", 3) == 2 and _choice("the second one", 3) == 2
    assert _choice("last", 3) == 3 and _choice("third please", 2) is None
    assert _choice("whenever", 3) is None and _choice("7", 3) is None


class Env:
    def __init__(self, engine: Engine, db_url: str, lab: Any) -> None:
        self.factory: sessionmaker[Session] = make_session_factory(engine)
        self.s = self.factory()
        self.settings = make_settings(db_url)
        index = RetrievalIndex(
            self.factory,
            HashingEmbedder(),
            hashing_store_from_db(self.factory),
            None,
            self.settings,
        )
        self.svc = ChatService(self.s, FixedClock(NOW), self.settings, None, index, lab=lab)

    def actor(self, key: str = "P010") -> Any:
        uid = self.s.scalar(select(User.id).where(User.email == patient_email(key)))
        assert uid is not None
        return load_current_user(self.s, uid)

    def chat(self, actor: Any) -> tuple[str, Any]:
        chat, _ = self.svc.create_session(actor)
        return chat.id, actor

    def say(self, sid: str, actor: Any, text: str) -> Any:
        turn = self.svc.post_message(sid, text, actor=actor)
        self.s.flush()
        return turn


@pytest.fixture
def lab_factory() -> sessionmaker[Session]:
    f = lab_sessions(lab_engine(":memory:"))
    seed_lab(f, NOW)
    return f


@pytest.fixture
def env(api_engine: Engine, api_db_url: str, lab_factory: sessionmaker[Session]) -> Iterator[Env]:
    server = build_lab_server(lab_factory, FixedClock(NOW), bound=CLINIC_CLIENT)
    e = Env(api_engine, api_db_url, McpLabClient(lambda: server))
    yield e
    e.s.rollback()
    e.s.close()


def test_status_reply_is_a_template(env: Env) -> None:
    sid, me = env.chat(env.actor())
    t = env.say(sid, me, "is my lab report ready?")
    assert t.intent is ChatIntent.LAB_STATUS and t.mode == "fixed"
    assert "HbA1c" in t.reply and "will review it with you" in t.reply
    assert "Lipid profile" in t.reply and "schedule a pickup" in t.reply
    assert not any(v in t.reply for v in VALUES)  # never the lab's notes or a value


def test_interpretation_is_refused_and_names_the_doctor(env: Env) -> None:
    sid, me = env.chat(env.actor())
    t = env.say(sid, me, "my report says HbA1c 8.9, is that bad?")
    assert t.intent is ChatIntent.MEDICAL_QUESTION
    assert "Dr. Vikram Shetty" in t.reply and "go through your report" in t.reply
    assert "bad" not in t.reply.lower().replace("is that bad", "")


def test_pickup_needs_choice_readback_and_explicit_yes(env: Env) -> None:
    sid, me = env.chat(env.actor())
    t = env.say(sid, me, "can you book a sample pickup")
    assert "1." in t.reply and "Which one suits you" in t.reply  # one order needs a pickup
    t = env.say(sid, me, "the second one")
    assert "Reply **yes** to confirm" in t.reply
    t = env.say(sid, me, "yes but is it early?")  # a hedge never writes
    assert "Reply **yes**" in t.reply
    order = env.s.scalar(select(LabOrder).where(LabOrder.lab_order_ref == "LAB-1002"))
    assert order is not None and order.pickup_window_start is None
    t = env.say(sid, me, "yes")
    assert "is booked for" in t.reply and "lab:pickup_booked" in t.flags
    env.s.refresh(order)
    assert order.status is LabOrderStatus.SAMPLE_SCHEDULED and order.pickup_window_start
    chat = env.s.get(ChatSession, sid)
    assert chat is not None and chat.pending_clarification is None


def test_pickup_can_be_declined_or_interrupted(env: Env) -> None:
    sid, me = env.chat(env.actor())
    env.say(sid, me, "schedule a sample pickup please")
    t = env.say(sid, me, "no thanks")
    assert "haven't booked" in t.reply
    env.say(sid, me, "schedule a sample pickup please")
    t = env.say(sid, me, "bleach splashed in my eye")  # safety first, mid-flow
    assert t.intent is ChatIntent.EMERGENCY


def test_signed_out_and_no_orders(env: Env) -> None:
    chat, token = env.svc.create_session(None)
    anon = env.svc.post_message(chat.id, "is my lab report ready?", actor=None, anon_token=token)
    assert "sign in" in anon.reply
    sid, me = env.chat(env.actor("P020"))
    assert "don't see any lab tests" in env.say(sid, me, "is my test result out?").reply


def test_lab_down(api_engine: Engine, api_db_url: str) -> None:
    def boom() -> Any:
        raise ConnectionError("down")

    e = Env(api_engine, api_db_url, McpLabClient(boom, timeout_s=2))
    try:
        sid, me = e.chat(e.actor())
        assert "couldn't be reached" in e.say(sid, me, "is my lab report ready?").reply
        assert "can't reach the lab" in e.say(sid, me, "book a sample pickup").reply
    finally:
        e.s.rollback()
        e.s.close()
