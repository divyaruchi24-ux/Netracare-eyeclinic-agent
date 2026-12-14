"""`python -m netracare.deploy`: migrate, seed only an empty DB, sync the KB (idempotent)."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import func, select

from netracare import deploy
from netracare.config import Settings
from netracare.db.models import KbChunk, User
from netracare.db.session import make_engine, make_session_factory


def _counts(url: str) -> tuple[int, int]:
    engine = make_engine(url)
    with make_session_factory(engine)() as s:
        out = (
            s.scalar(select(func.count()).select_from(User)) or 0,
            s.scalar(select(func.count()).select_from(KbChunk)) or 0,
        )
    engine.dispose()
    return out


def test_bootstrap_is_idempotent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    url = f"sqlite:///{(tmp_path / 'fresh.db').as_posix()}"
    settings = Settings(_env_file=None, database_url=url, opik_enabled=False)  # type: ignore[call-arg]
    monkeypatch.setattr(deploy, "get_settings", lambda: settings)
    assert deploy.is_empty(settings)  # no tables yet
    assert deploy.main([]) == 0
    users, chunks = _counts(url)
    assert users > 10 and chunks > 50
    assert not deploy.is_empty(settings)
    assert deploy.main([]) == 0  # a restart: no second seed, KB unchanged
    assert _counts(url) == (users, chunks)
