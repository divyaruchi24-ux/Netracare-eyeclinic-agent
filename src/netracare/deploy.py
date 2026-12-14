"""`python -m netracare.deploy`: bring the database up to date before the API starts.

Render's free web services have no shell and no pre-deploy hook, so the API's start command
runs this first. It is idempotent and safe on every start:

1. `alembic upgrade head`;
2. seed the demo clinic **only if the database is empty** (a fresh or re-created free Postgres;
   re-seeding a live database would add new relative-date leaves);
3. sync the KB into `kb_chunks` (changed documents only). Vectors are *not* embedded here:
   the API rebuilds them in the background from `kb_chunks` (`RAG_WARMUP_ON_START`), so a slow
   0.1-CPU instance starts serving quickly.
"""

from __future__ import annotations

import sys
from pathlib import Path

from sqlalchemy import func, inspect, select

from netracare.config import Settings, get_settings
from netracare.log import get_logger

log = get_logger(__name__)


def migrate(settings: Settings) -> None:
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(Path("alembic.ini")))
    cfg.set_main_option("sqlalchemy.url", settings.database_url)
    command.upgrade(cfg, "head")


def is_empty(settings: Settings) -> bool:
    from netracare.db.models import User
    from netracare.db.session import make_engine, make_session_factory

    engine = make_engine(settings.database_url)
    try:
        if "users" not in inspect(engine).get_table_names():
            return True
        with make_session_factory(engine)() as s:
            return not s.scalar(select(func.count()).select_from(User))
    finally:
        engine.dispose()


def seed(settings: Settings) -> None:
    from netracare.db.session import make_engine, make_session_factory
    from netracare.domain.clock import SystemClock, clinic_today
    from netracare.seed.runner import Seeder

    engine = make_engine(settings.database_url)
    with make_session_factory(engine)() as s:
        result = Seeder(
            s,
            data_dir=Path("seed/data"),
            kb_dir=Path(settings.kb_dir),
            root=Path(),
            today=clinic_today(SystemClock(), settings.tz),
            tz=settings.tz,
            password=settings.seed_default_password.get_secret_value(),
        ).run()
        s.commit()
    engine.dispose()
    log.info("deploy.seeded", inserted=result.inserted)


def sync_kb(settings: Settings) -> None:
    """KB rows only (cheap hashing embedder + a throwaway store): the API embeds for real."""
    from netracare.db.session import make_engine, make_session_factory
    from netracare.rag.embeddings import HashingEmbedder
    from netracare.rag.ingest import Ingestor
    from netracare.rag.vector_store import InMemoryVectorStore

    engine = make_engine(settings.database_url)
    report = Ingestor(make_session_factory(engine), HashingEmbedder(), InMemoryVectorStore()).run(
        Path(settings.kb_dir), root=Path()
    )
    engine.dispose()
    log.info("deploy.kb_synced", docs=report.docs_seen, written=report.chunks_written)


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    migrate(settings)
    if is_empty(settings):
        seed(settings)
    else:
        log.info("deploy.seed_skipped", reason="database already has users")
    sync_kb(settings)
    print("deploy bootstrap: migrated, seeded-if-empty, KB synced")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main(sys.argv[1:]))
