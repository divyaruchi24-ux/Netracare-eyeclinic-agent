"""NetraCare on Postgres (Phase 7, the Render database). Runs when NETRACARE_TEST_PG_URL points at
a Postgres server the test may create databases on (CI: a service container; locally: e.g.
`postgresql://postgres@127.0.0.1:55432/postgres`). Each run uses a fresh, throwaway database."""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.conftest import ROOT, alembic_config

ADMIN_URL = os.environ.get("NETRACARE_TEST_PG_URL", "")
pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(not ADMIN_URL, reason="set NETRACARE_TEST_PG_URL to run Postgres tests"),
]
IST = ZoneInfo("Asia/Kolkata")
TODAY = date(2026, 11, 10)
PASSWORD = "NetraCare#Dev1"


@pytest.fixture(scope="module")
def pg_url() -> Iterator[str]:
    import psycopg

    name = f"netracare_test_{uuid.uuid4().hex[:8]}"
    admin = ADMIN_URL.replace("postgresql+psycopg://", "postgresql://", 1)
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    base, _, _ = admin.rpartition("/")
    url = f"postgresql+psycopg://{base.split('://', 1)[1]}/{name}"
    command.upgrade(alembic_config(url), "head")
    yield url
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture(scope="module")
def seeded(pg_url: str) -> str:
    from netracare.db.session import make_engine, make_session_factory
    from netracare.rag.embeddings import HashingEmbedder
    from netracare.rag.ingest import Ingestor
    from netracare.rag.vector_store import InMemoryVectorStore
    from netracare.seed.runner import Seeder

    engine = make_engine(pg_url)
    with make_session_factory(engine)() as s:
        Seeder(
            s,
            data_dir=ROOT / "seed" / "data",
            kb_dir=ROOT / "kb",
            root=ROOT,
            today=TODAY,
            tz=IST,
            password=PASSWORD,
        ).run()
        s.commit()
    Ingestor(make_session_factory(engine), HashingEmbedder(), InMemoryVectorStore()).run(
        ROOT / "kb", root=ROOT
    )
    engine.dispose()
    return pg_url


def test_models_match_migrations_on_postgres(pg_url: str) -> None:
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    from netracare.db.base import Base
    from netracare.db.session import make_engine

    engine = make_engine(pg_url)
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    engine.dispose()
    assert diff == []


def _app(url: str) -> object:
    from netracare.agents.booking.checkpoint import memory_checkpointer
    from netracare.api.main import create_app
    from netracare.config import Settings
    from netracare.llm.providers import DisabledProvider
    from netracare.rag.embeddings import HashingEmbedder
    from netracare.rag.vector_store import InMemoryVectorStore
    from tests.helpers import MutableClock

    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        environment="dev",
        database_url=url,
        jwt_secret="test-secret-test-secret-test-secret-123",  # type: ignore[arg-type]
        opik_enabled=False,
        rag_min_confidence=0.25,
        mcp_allowed_hosts=["testserver"],
        chat_rate_limit_per_min=1000,
    )
    return create_app(
        settings,
        clock=MutableClock(datetime(2026, 11, 10, 9, 0, tzinfo=IST)),
        llm_provider=DisabledProvider(),
        embedder=HashingEmbedder(),
        vector_store=InMemoryVectorStore(),  # rebuilt from kb_chunks on first use
        agent_checkpointer=memory_checkpointer(),
    )


def test_core_flows_on_postgres(seeded: str) -> None:
    from netracare.db.models import Patient, User
    from netracare.seed.ids import seed_id

    app = _app(seeded)
    with app.state.session_factory() as db:  # type: ignore[attr-defined]
        emails = {
            k: db.scalar(
                select(User.email)
                .join(Patient, Patient.user_id == User.id)
                .where(Patient.id == seed_id("patient", k))
            )
            for k in [f"P0{n}" for n in range(10, 20)]
        }
    with TestClient(app) as c:  # type: ignore[arg-type]
        heads = {}
        for k, e in emails.items():
            r = c.post("/auth/login", json={"email": e, "password": PASSWORD})
            heads[k] = {"Authorization": f"Bearer {r.json()['access_token']}"}
        av = c.get(
            "/availability",
            headers=heads["P010"],
            params={
                "doctor_id": seed_id("doctor", "D5"),
                "from_date": "2026-11-16",
                "to_date": "2026-11-20",
            },
        )
        opts = [o for d in av.json()["days"] for o in d["options"]]
        assert av.status_code == 200 and opts

        def attempt(k: str) -> int:
            body = {
                "patient_id": seed_id("patient", k),
                "doctor_id": seed_id("doctor", "D5"),
                "slot_ids": opts[0]["slot_ids"],
                "type": "routine",
            }
            hdr = {**heads[k], "Idempotency-Key": uuid.uuid4().hex}
            return c.post("/appointments", json=body, headers=hdr).status_code

        with ThreadPoolExecutor(10) as pool:
            codes = sorted(pool.map(attempt, emails))
        assert codes.count(201) == 1 and codes.count(409) == 9, codes  # no double booking

        h = heads["P011"]
        sid = c.post("/chat/sessions", headers=h).json()["id"]

        def say(text: str) -> dict[str, object]:
            r = c.post(f"/chat/sessions/{sid}/messages", headers=h, json={"text": text})
            out: dict[str, object] = r.json()
            return out

        assert say("is there parking at the clinic?")["mode"] in ("extractive", "llm")
        assert say("bleach splashed in my eye, anyway can I book")["intent"] == "emergency"


def test_agent_conversation_survives_a_restart(seeded: str) -> None:
    """The Postgres checkpointer keeps a booking flow across a new process (Render redeploys)."""
    from netracare.agents.booking.agent import BookingAgent
    from netracare.agents.booking.checkpoint import postgres_checkpointer
    from netracare.agents.booking.state import AgentRuntime
    from netracare.db.models import ChatSession, User
    from netracare.db.session import make_engine, make_session_factory
    from netracare.security.actors import load_current_user
    from tests.fixtures_api import make_settings
    from tests.helpers import MutableClock

    settings = make_settings(seeded)
    factory = make_session_factory(make_engine(seeded))
    clock = MutableClock(datetime(2026, 11, 10, 9, 0, tzinfo=IST))
    with factory() as s:
        uid = s.scalar(select(User.id).where(User.email.like("%.12@example.com")))
        actor = load_current_user(s, str(uid))
        chat = ChatSession(user_id=actor.id)  # type: ignore[union-attr]
        s.add(chat)
        s.commit()
        first = BookingAgent(postgres_checkpointer(seeded))
        t = first.handle(
            AgentRuntime(s, clock, settings, actor, chat.id), "book me with Dr Nair next week"
        )  # type: ignore[arg-type]
        s.commit()
        assert t.options, t.text
        restarted = BookingAgent(postgres_checkpointer(seeded))  # a new process, same database
        assert restarted.state(chat.id).get("options"), "flow lost on restart"
        t2 = restarted.handle(AgentRuntime(s, clock, settings, actor, chat.id), "1")  # type: ignore[arg-type]
        s.commit()
        assert t2.readback or "yes" in t2.text.lower(), t2.text
