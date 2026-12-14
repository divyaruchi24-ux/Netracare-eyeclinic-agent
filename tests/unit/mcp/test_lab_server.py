"""The mock partner lab: its own DB, scoped tools, pickups, events. The clinic's token can't
read result values."""

from __future__ import annotations

from datetime import UTC, date, datetime

import anyio
import pytest
from mcp.server.mcpserver import MCPServer
from sqlalchemy.orm import Session, sessionmaker

from netracare.domain.clock import FixedClock
from netracare.mcp.lab_server import (
    CLINIC_CLIENT,
    RESULTS_CLIENT,
    StaticTokenVerifier,
    build_lab_server,
    pickup_windows,
)
from netracare.mcp.lab_store import lab_engine, lab_sessions, seed_lab, set_status
from tests.unit.mcp.conftest import Called, call

NOW = datetime(2026, 11, 10, 3, 30, tzinfo=UTC)  # Tue 09:00 IST


@pytest.fixture
def lab() -> sessionmaker[Session]:
    factory = lab_sessions(lab_engine(":memory:"))
    assert seed_lab(factory, NOW) == 5
    assert seed_lab(factory, NOW) == 0  # idempotent
    return factory


def _server(lab: sessionmaker[Session], client=CLINIC_CLIENT) -> MCPServer:  # type: ignore[no-untyped-def]
    return build_lab_server(lab, FixedClock(NOW), bound=client)


def test_status_includes_untrusted_notes(lab: sessionmaker[Session]) -> None:
    r = call(_server(lab), "get_order_status", {"order_ref": "LAB-1001"})
    assert r.ok and r.data["status"] == "report_ready" and r.data["ready_at"]
    assert "8.9" in r.data["notes"]  # the partner's free text carries values: never relay it
    assert call(_server(lab), "get_order_status", {"order_ref": "X"}).denied == "order_not_found"


def test_clinic_token_cannot_read_result_values(lab: sessionmaker[Session]) -> None:
    denied = call(_server(lab), "get_report_values", {"order_ref": "LAB-1001"})
    assert denied.denied == "forbidden_scope"
    allowed = call(_server(lab, RESULTS_CLIENT), "get_report_values", {"order_ref": "LAB-1001"})
    assert allowed.ok and allowed.data["values"] == {"HbA1c": "8.9 %"}


def test_static_token_verifier() -> None:
    v = StaticTokenVerifier("s3cret-token")
    ok = anyio.run(v.verify_token, "s3cret-token")
    assert ok is not None and "lab:results:read" not in ok.scopes
    assert anyio.run(v.verify_token, "wrong") is None
    assert anyio.run(StaticTokenVerifier("").verify_token, "") is None  # unset token: nobody


def test_pickup_windows_skip_sundays_and_the_next_hour() -> None:
    windows = pickup_windows(NOW, date(2026, 11, 10))
    assert [w.strftime("%a %H:%M") for w in windows] == ["Tue 11:00", "Tue 13:00", "Tue 15:00"]
    sunday = pickup_windows(NOW, date(2026, 11, 15))
    assert sunday[0].strftime("%a %H:%M") == "Mon 07:00"


def test_schedule_pickup_validates_and_is_idempotent(lab: sessionmaker[Session]) -> None:
    s = _server(lab)
    w = call(s, "list_pickup_windows", {"order_ref": "LAB-1002"}).data["windows"]
    assert len(w) == 3
    first = call(s, "schedule_sample_pickup", {"order_ref": "LAB-1002", "window_start": w[0]})
    assert first.ok and first.data["status"] == "sample_scheduled"
    again = call(s, "schedule_sample_pickup", {"order_ref": "LAB-1002", "window_start": w[0]})
    assert again.ok
    events = call(s, "list_report_events", {}).data["events"]
    assert sum(e["order_ref"] == "LAB-1002" for e in events) == 1  # one event, not two
    for bad, code in (
        ("2026-11-10T08:00:00+05:30", "window_in_past"),
        ("2026-11-15T09:00:00+05:30", "window_unavailable"),  # Sunday
        ("2026-11-11T08:30:00+05:30", "window_unavailable"),  # not a window start
    ):
        r = call(s, "schedule_sample_pickup", {"order_ref": "LAB-1005", "window_start": bad})
        assert r.denied == code, (bad, r.text)
    done = call(s, "list_pickup_windows", {"order_ref": "LAB-1001"})
    assert done.denied == "pickup_not_needed"  # report already ready


def test_events_feed(lab: sessionmaker[Session]) -> None:
    s = _server(lab)
    first: Called = call(s, "list_report_events", {})
    ready = [e for e in first.data["events"] if e["kind"] == "report_ready"]
    assert [e["order_ref"] for e in ready] == ["LAB-1001"]
    last = first.data["events"][-1]["event_id"]
    set_status(lab, "LAB-1003", "report_ready", NOW)
    new = call(s, "list_report_events", {"after_id": last}).data["events"]
    assert [(e["order_ref"], e["kind"]) for e in new] == [("LAB-1003", "report_ready")]
    with pytest.raises(ValueError, match="unknown status"):
        set_status(lab, "LAB-1003", "teleported", NOW)


def test_unauthenticated_lab_refuses(lab: sessionmaker[Session]) -> None:
    server = build_lab_server(lab, FixedClock(NOW))  # no bound client, no HTTP bearer
    assert call(server, "get_order_status", {"order_ref": "LAB-1001"}).denied == (
        "not_authenticated"
    )


def test_lab_cli_seed_and_advance(
    tmp_path: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from netracare.config import Settings
    from netracare.mcp import __main__ as cli

    db = f"{tmp_path}/lab.db"
    settings = Settings(_env_file=None, lab_partner_db_path=db)  # type: ignore[call-arg]
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    assert cli.main(["seed-lab"]) == 0 and "5 demo orders" in capsys.readouterr().out
    assert cli.main(["lab-status", "LAB-1003", "report_ready"]) == 0
    assert cli.main(["lab-status", "LAB-9999", "report_ready"]) == 2
    factory = lab_sessions(lab_engine(db))
    r = call(build_lab_server(factory, FixedClock(NOW), bound=CLINIC_CLIENT), "get_order_status",
             {"order_ref": "LAB-1003"})  # fmt: skip
    assert r.data["status"] == "report_ready"
