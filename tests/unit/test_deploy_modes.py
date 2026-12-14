"""Phase 7 deployment modes: Postgres URLs, vector self-heal, BM25-only, embedded lab."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from netracare.config import Settings
from netracare.db.session import make_session_factory
from netracare.mcp.lab_client import lab_port_for
from netracare.rag.embeddings import HashingEmbedder
from netracare.rag.retriever import RetrievalIndex
from netracare.rag.vector_store import InMemoryVectorStore
from tests.fixtures_api import make_settings


def _settings(**kw: Any) -> Settings:
    return Settings(_env_file=None, **kw)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("postgres://u:p@h:5432/db", "postgresql+psycopg://u:p@h:5432/db"),
        ("postgresql://u:p@h/db", "postgresql+psycopg://u:p@h/db"),
        ("postgresql+psycopg://u@h/db", "postgresql+psycopg://u@h/db"),
        ("sqlite:///./data/x.db", "sqlite:///./data/x.db"),
    ],
)
def test_database_url_gets_the_psycopg_driver(given: str, expected: str) -> None:
    s = _settings(database_url=given)
    assert s.database_url == expected
    assert s.is_postgres is expected.startswith("postgresql")


def test_stale_vectors_are_rebuilt_from_kb_chunks(api_engine: Engine, api_db_url: str) -> None:
    factory = make_session_factory(api_engine)
    store = InMemoryVectorStore()  # a fresh instance: nothing on disk
    index = RetrievalIndex(factory, HashingEmbedder(), store, None, make_settings(api_db_url))
    index.load()
    assert store.ids() and store.get_fingerprint() == index.fingerprint
    res = index.retrieve("is there parking at the clinic")
    assert res.mode == "hybrid" and res.chunks


def test_rebuild_can_be_off_or_fail_safely(api_engine: Engine, api_db_url: str) -> None:
    factory = make_session_factory(api_engine)
    off = make_settings(api_db_url).model_copy(update={"rag_rebuild_on_stale": False})
    store = InMemoryVectorStore()
    RetrievalIndex(factory, HashingEmbedder(), store, None, off).load()
    assert store.ids() == set()  # left stale: BM25-only

    class Broken(HashingEmbedder):
        def embed_documents(self, texts: list[str]) -> list[list[float]]:
            raise RuntimeError("model download failed")

    index = RetrievalIndex(
        factory, Broken(), InMemoryVectorStore(), None, make_settings(api_db_url)
    )
    index.load()
    assert index.retrieve("parking").mode == "bm25_only"  # chat keeps working


def test_vectors_off_uses_bm25_only_without_a_model(app: FastAPI) -> None:
    from netracare.api.deps import build_rag_components, retrieval_index_for

    app.state.settings = app.state.settings.model_copy(update={"rag_vectors": False})
    app.state.rag_embedder = app.state.rag_store = None
    embedder, store, _ = build_rag_components(app.state)
    assert isinstance(embedder, HashingEmbedder) and store.ids() == set()
    app.state.retrieval_index = None
    assert retrieval_index_for(app.state).retrieve("parking").mode == "bm25_only"


def test_lab_modes() -> None:
    assert lab_port_for(_settings(lab_mode="off")) is None
    assert lab_port_for(_settings(lab_mode="http")) is None  # no LAB_MCP_TOKEN: labs off
    assert lab_port_for(_settings(lab_mode="http", lab_mcp_token="t")) is not None
    embedded = lab_port_for(_settings(lab_mode="embedded"))
    assert embedded is not None
    assert embedded.get_order_status("LAB-1001")["status"] == "report_ready"


def test_warmup_builds_the_index_at_startup(app: FastAPI) -> None:
    import time

    app.state.settings = app.state.settings.model_copy(update={"rag_warmup_on_start": True})
    with TestClient(app):
        for _ in range(100):
            if app.state.retrieval_index is not None:
                break
            time.sleep(0.05)
    assert app.state.retrieval_index is not None
