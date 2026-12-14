"""Agent Skills: every skill loads, validates against the MCP scopes, and its script runs
against the (seeded, in-memory) clinic server as the right role."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import anyio
import pytest
from fastapi.testclient import TestClient
from mcp.client.client import Client
from mcp.server.mcpserver import MCPServer
from sqlalchemy import Engine

from netracare.domain.clock import FixedClock
from netracare.mcp.clinic_server import ClinicDeps, build_clinic_server
from netracare.mcp.lab_client import McpLabClient
from netracare.mcp.lab_server import CLINIC_CLIENT, build_lab_server
from netracare.mcp.lab_store import lab_engine, lab_sessions, seed_lab
from netracare.skills.__main__ import main as skills_cli
from netracare.skills.registry import load_skill, load_skills, run_module
from tests.fixtures_api import DOCTOR_EMAILS, Headers, did, patient_email
from tests.unit.mcp.conftest import principal_for

ROOT = Path(__file__).resolve().parents[3]
SKILLS = ROOT / "skills"
EXPECTED = {
    "booking-skill",
    "clinic-faq-skill",
    "visit-summary-skill",
    "triage-escalation-skill",
    "lab-status-skill",
}


def test_all_skills_are_valid() -> None:
    skills = load_skills(SKILLS)
    assert {s.name for s in skills} == EXPECTED
    for s in skills:
        assert s.valid, (s.name, s.errors)
        assert s.scripts and len(s.description) > 40
    assert skills_cli(["validate"]) == 0
    assert skills_cli(["list"]) == 0 and skills_cli(["nope"]) == 2


def test_broken_skills_fail_validation(tmp_path: Path) -> None:
    bad = tmp_path / "bad-skill"
    (bad / "scripts").mkdir(parents=True)
    (bad / "SKILL.md").write_text(
        "---\nname: other-name\ndescription: x\nmetadata:\n  roles: [patient, wizard]\n"
        "  mcp_tools: [list_pending_approvals, rm_rf]\n---\nbody\n",
        encoding="utf-8",
    )
    (bad / "scripts" / "go.py").write_text("def run(c, a):\n    return {}\n", encoding="utf-8")
    errors = " | ".join(load_skill(bad).errors)
    for needle in (
        "must equal the folder name",
        "unknown role 'wizard'",
        "unknown clinic MCP tool 'rm_rf'",
        "may not use 'list_pending_approvals'",
        "async def run",
    ):
        assert needle in errors, needle
    (bad / "SKILL.md").write_text("no frontmatter", encoding="utf-8")
    assert "frontmatter" in load_skill(bad).errors[0]
    (bad / "SKILL.md").unlink()
    assert load_skill(bad).errors == ["missing SKILL.md"]


def test_client_helper_copies_must_match(tmp_path: Path) -> None:
    import shutil

    for name in ("booking-skill", "clinic-faq-skill"):
        shutil.copytree(SKILLS / name, tmp_path / name)
    (tmp_path / "clinic-faq-skill" / "scripts" / "_client.py").write_text("# drifted\n")
    assert all("differs between skills" in " ".join(s.errors) for s in load_skills(tmp_path))


def test_client_helper_needs_a_token(monkeypatch: pytest.MonkeyPatch) -> None:
    helper = run_module(SKILLS / "booking-skill" / "scripts" / "_client.py")
    monkeypatch.delenv("NETRACARE_MCP_TOKEN", raising=False)
    with pytest.raises(SystemExit, match="NETRACARE_MCP_TOKEN"):
        helper._transport()
    monkeypatch.setenv("NETRACARE_MCP_TOKEN", "t")
    monkeypatch.setenv("NETRACARE_MCP_URL", "http://localhost:8001/mcp")
    assert helper._transport() is not None
    monkeypatch.delenv("NETRACARE_MCP_URL")
    assert helper._transport().args[-2:] == ["serve", "clinic"]  # stdio fallback


def _run(server: MCPServer, skill: str, script: str, args: dict[str, Any]) -> dict[str, Any]:
    module = run_module(SKILLS / skill / "scripts" / script)

    async def go() -> dict[str, Any]:
        async with Client(server) as client:
            out: dict[str, Any] = await module.run(client, args)
            return out

    return anyio.run(go)


@pytest.fixture
def as_user(clinic_deps: ClinicDeps, api_engine: Engine) -> Callable[[str], MCPServer]:
    lab_db = lab_sessions(lab_engine(":memory:"))
    seed_lab(lab_db, datetime(2026, 11, 10, 3, 30, tzinfo=UTC))
    lab = build_lab_server(
        lab_db, FixedClock(datetime(2026, 11, 10, 3, 30, tzinfo=UTC)), bound=CLINIC_CLIENT
    )
    port = McpLabClient(lambda: lab)
    deps = replace(clinic_deps, lab=lambda: port)
    return lambda email: build_clinic_server(deps, bound=principal_for(api_engine, email))


def test_booking_skill_end_to_end(as_user: Callable[[str], MCPServer]) -> None:
    s = as_user(patient_email("P010"))
    found = _run(
        s,
        "booking-skill",
        "booking.py",
        {"cmd": "find", "doctor": "Dr Nair", "from": "2026-11-12", "to": "2026-11-20"},
    )
    assert found["ok"] and len(found["options"]) == 3
    opt = found["options"][0]
    prev = _run(
        s,
        "booking-skill",
        "booking.py",
        {"cmd": "preview", "doctor_id": opt["doctor_id"], "slot": opt["slot_ids"]},
    )
    assert prev["ok"] and prev["data"]["readback"]["doctor_name"] == "Dr. Kavya Nair"
    done = _run(
        s,
        "booking-skill",
        "booking.py",
        {"cmd": "confirm", "token": prev["data"]["confirmation_token"]},
    )
    assert done["ok"] and done["data"]["appointment_id"]
    listed = _run(s, "booking-skill", "booking.py", {"cmd": "list"})
    assert done["data"]["appointment_id"] in {
        a["appointment_id"] for a in listed["data"]["appointments"]
    }
    by_specialty = _run(
        s,
        "booking-skill",
        "booking.py",
        {"cmd": "find", "specialty": "GLAUCOMA", "from": "2026-11-12", "to": "2026-11-20"},
    )
    assert by_specialty["options"] and by_specialty["options"][0]["doctor_id"] == did("D3")
    nobody = _run(
        s,
        "booking-skill",
        "booking.py",
        {"cmd": "find", "doctor": "Dr Who", "from": "2026-11-12", "to": "2026-11-20"},
    )
    assert nobody["error"] == "doctor_not_found"


def test_faq_skill(as_user: Callable[[str], MCPServer]) -> None:
    s = as_user(patient_email("P010"))
    r = _run(s, "clinic-faq-skill", "ask.py", {"question": "is there parking at the clinic"})
    assert r["answerable"] and r["sources"][0]["n"] == 1
    r = _run(s, "clinic-faq-skill", "ask.py", {"question": "do you do hair transplant surgery"})
    assert r["answerable"] is False and r["sources"] == []


def test_triage_skill_returns_the_script_verbatim(as_user: Callable[[str], MCPServer]) -> None:
    from netracare.guardrails import scripts

    r = _run(
        as_user(patient_email("P010")),
        "triage-escalation-skill",
        "assess.py",
        {"text": "bleach splashed in my eye"},
    )
    assert r["level"] == "emergency" and r["front_desk_alerted"]
    assert scripts.EMERGENCY_BULLETS in r["message"]


def test_visit_summary_skill_is_doctor_only(as_user: Callable[[str], MCPServer]) -> None:
    doctor = as_user(DOCTOR_EMAILS["D5"])
    assert _run(doctor, "visit-summary-skill", "summary.py", {"cmd": "list"})["ok"]
    r = _run(
        doctor,
        "visit-summary-skill",
        "summary.py",
        {"cmd": "draft", "appointment_id": "not-mine", "notes": "Routine review."},
    )
    assert not r["ok"] and "reminder" not in r
    patient = as_user(patient_email("P010"))
    r = _run(
        patient,
        "visit-summary-skill",
        "summary.py",
        {"cmd": "draft", "appointment_id": "x", "notes": "n"},
    )
    assert r["error"] == "tool_error" and "forbidden_scope" in r["message"]


def test_lab_status_skill(as_user: Callable[[str], MCPServer]) -> None:
    s = as_user(patient_email("P010"))
    st = _run(s, "lab-status-skill", "labs.py", {"cmd": "status"})
    assert st["ok"] and len(st["orders"]) == 2
    assert not any(v in str(st) for v in ("8.9", "fine", "notes"))
    lipid = next(o for o in st["orders"] if o["test_name"] == "Lipid profile")
    w = _run(s, "lab-status-skill", "labs.py", {"cmd": "windows", "order_id": lipid["order_id"]})
    windows = w["data"]["windows"]
    prev = _run(
        s,
        "lab-status-skill",
        "labs.py",
        {"cmd": "preview", "order_id": lipid["order_id"], "window": windows[0]},
    )
    assert prev["ok"] and prev["data"]["readback"]["test_name"] == "Lipid profile"
    done = _run(
        s,
        "lab-status-skill",
        "labs.py",
        {"cmd": "confirm", "token": prev["data"]["confirmation_token"]},
    )
    assert done["ok"] and done["data"]["status"] == "sample_scheduled"


def test_unknown_commands_are_reported(as_user: Callable[[str], MCPServer]) -> None:
    s = as_user(patient_email("P010"))
    for skill, script in (
        ("booking-skill", "booking.py"),
        ("lab-status-skill", "labs.py"),
        ("visit-summary-skill", "summary.py"),
    ):
        assert _run(s, skill, script, {"cmd": "dance"})["error"] == "unknown_command"


def test_admin_skills_endpoint(client: TestClient, admin_headers: Headers) -> None:
    rows = client.get("/admin/skills", headers=admin_headers).json()
    assert {r["name"] for r in rows} == EXPECTED and all(r["valid"] for r in rows)


def test_more_validation_rules(tmp_path: Path) -> None:
    s = tmp_path / "Bad_Name"
    (s / "scripts").mkdir(parents=True)
    (s / "SKILL.md").write_text(
        "---\nname: Bad_Name\ndescription: '" + "x" * 1100 + "'\n---\n\n", encoding="utf-8"
    )
    (s / "scripts" / "broken.py").write_text("raise RuntimeError('boom')\n", encoding="utf-8")
    errors = " | ".join(load_skill(s).errors)
    for needle in (
        "lowercase letters",
        "longer than 1024",
        "no instructions",
        "metadata.roles is required",
        "metadata.mcp_tools is required",
        "import failed: RuntimeError",
    ):
        assert needle in errors, needle
    empty = tmp_path / "empty-skill"
    (empty / "scripts").mkdir(parents=True)
    (empty / "SKILL.md").write_text("---\nname: empty-skill\n---\nbody\n", encoding="utf-8")
    errors = " | ".join(load_skill(empty).errors)
    assert "description is required" in errors and "no script" in errors
    listed = tmp_path / "list-fm"
    listed.mkdir()
    (listed / "SKILL.md").write_text("---\n- a\n- b\n---\nbody\n", encoding="utf-8")
    assert "mapping" in load_skill(listed).errors[0]
    assert load_skills(tmp_path / "missing") == []
    with pytest.raises(ImportError):
        run_module(tmp_path / "nope.txt")
