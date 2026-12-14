"""Checkpointers for the booking agent.

* SQLite in a separate file (local): keeps checkpoint writes away from the main database's
  BEGIN IMMEDIATE lock.
* Postgres (when DATABASE_URL is Postgres, e.g. Render, which has no persistent disk): the same
  database, own tables (`checkpoints*`), a small connection pool. Conversations then survive
  restarts and redeploys.
* Memory (tests).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from netracare.config import Settings


def make_checkpointer(settings: Settings) -> Any:
    if settings.is_postgres:
        return postgres_checkpointer(settings.database_url)
    from langgraph.checkpoint.sqlite import SqliteSaver

    path = Path(settings.agent_checkpoint_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    saver = SqliteSaver(conn)
    saver.setup()
    return saver


def postgres_checkpointer(database_url: str) -> Any:  # pragma: no cover - needs Postgres
    from langgraph.checkpoint.postgres import PostgresSaver
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool

    url = database_url.replace("postgresql+psycopg://", "postgresql://", 1)
    pool = ConnectionPool(
        url,
        min_size=1,
        max_size=3,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        check=ConnectionPool.check_connection,  # free-tier databases drop idle connections
        open=True,
    )
    saver = PostgresSaver(pool)  # type: ignore[arg-type]  # rows are dicts (row_factory above)
    saver.setup()
    return saver


def memory_checkpointer() -> Any:
    from langgraph.checkpoint.memory import InMemorySaver

    return InMemorySaver()
