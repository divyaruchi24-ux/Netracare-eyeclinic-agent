"""The clinic MCP server over the in-memory transport: scopes, record access, preview → confirm."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta

from mcp.server.mcpserver import MCPServer
from sqlalchemy import Engine, func, select

from netracare.db.models import Appointment, AuditLog, TriageAlert
from netracare.db.session import make_session_factory
from netracare.mcp.clinic_server import ClinicDeps, build_clinic_server
from netracare.mcp.scopes import TOOL_SCOPES
from tests.fixtures_api import (
    ADMIN,
    DOCTOR_EMAILS,
    FRONTDESK,
    did,
    guardian_email,
    patient_email,
    pid,
)
from tests.helpers import MutableClock
from tests.unit.mcp.conftest import call, read, tool_names

ServerFor = Callable[[str], MCPServer]
PATIENT = patient_email("P010")


def _count(engine: Engine) -> int:
    with make_session_factory(engine)() as s:
        return s.scalar(select(func.count()).select_from(Appointment)) or 0


def _options(server: MCPServer, code: str = "D5") -> list[dict[str, object]]:
    r = call(
        server,
        "get_availability",
        {"doctor_id": did(code), "from_date": "2026-11-12", "to_date": "2026-11-20"},
    )
    assert r.ok and r.data["options"], r.text
    return list(r.data["options"])


def test_every_tool_has_a_scope_and_lists_are_filtered_per_role(server_for: ServerFor) -> None:
    staff = tool_names(server_for(FRONTDESK))
    patient = tool_names(server_for(PATIENT))
    doctor = tool_names(server_for(DOCTOR_EMAILS["D5"]))
    admin = tool_names(server_for(ADMIN))
    assert (staff | patient | doctor | admin) <= set(TOOL_SCOPES)
    assert {"preview_booking", "confirm", "list_my_appointments"} <= patient
    assert not {"list_pending_approvals", "draft_visit_summary"} & patient
    assert "draft_visit_summary" in doctor and "preview_booking" not in doctor
    assert "list_pending_approvals" in staff and "list_my_appointments" not in staff
    assert "preview_booking" not in admin and "list_pending_approvals" in admin


def test_hidden_tools_are_also_enforced(server_for: ServerFor, api_engine: Engine) -> None:
    r = call(server_for(PATIENT), "list_pending_approvals")
    assert r.denied == "forbidden_scope"
    r = call(server_for(DOCTOR_EMAILS["D5"]), "preview_cancel", {"appointment_id": "x"})
    assert r.denied == "forbidden_scope"
    with make_session_factory(api_engine)() as s:
        actions = set(
            s.scalars(select(AuditLog.action).where(AuditLog.reason == "forbidden_scope"))
        )
    assert {"mcp.list_pending_approvals.denied", "mcp.preview_cancel.denied"} <= actions


def test_unauthenticated_server_refuses(clinic_deps: ClinicDeps) -> None:
    server = build_clinic_server(clinic_deps)  # no bound principal, no HTTP bearer
    assert call(server, "search_doctors").denied == "not_authenticated"
    assert tool_names(server) == set()


def test_directory_and_availability(server_for: ServerFor) -> None:
    s = server_for(PATIENT)
    r = call(s, "search_doctors", {"specialty": "RETINA"})
    assert [d["doctor_name"] for d in r.data["doctors"]] == ["Dr. Vikram Shetty"]
    assert call(s, "get_doctor", {"doctor_id": did("D5")}).data["code"] == "D5"
    assert call(s, "get_doctor", {"doctor_id": "nope"}).error == "doctor_not_found"
    assert _options(s)[0]["slot_ids"]
    bad = call(s, "get_availability", {"from_date": "not-a-date", "to_date": "2026-11-20"})
    assert bad.is_error  # schema validation, reported to the caller


def test_appointments_are_scoped_to_own_and_linked(server_for: ServerFor) -> None:
    r = call(server_for(PATIENT), "list_my_appointments", {"patient_id": pid("P011")})
    assert not r.ok and r.error == "patient_not_found"
    guardian = server_for(guardian_email("P000"))
    assert call(guardian, "list_my_appointments", {"patient_id": pid("P000")}).ok
    r = call(server_for(DOCTOR_EMAILS["D5"]), "list_my_appointments")
    assert r.ok and all(a["doctor_id"] == did("D5") for a in r.data["appointments"])


def test_preview_writes_nothing_then_confirm_books_once(
    server_for: ServerFor, api_engine: Engine
) -> None:
    s = server_for(PATIENT)
    opt = _options(s)[0]
    before = _count(api_engine)
    prev = call(
        s,
        "preview_booking",
        {"doctor_id": did("D5"), "slot_ids": opt["slot_ids"], "reason": "routine check"},
    )
    assert prev.ok, prev.text
    rb = prev.data["readback"]
    assert rb["action"] == "book" and rb["doctor_name"] == "Dr. Kavya Nair" and rb["patient"]
    assert rb["start_local"] == opt["start_local"]
    assert _count(api_engine) == before  # a preview never writes
    token = prev.data["confirmation_token"]
    first = call(s, "confirm", {"confirmation_token": token})
    assert first.ok, first.text
    assert _count(api_engine) == before + 1
    again = call(s, "confirm", {"confirmation_token": token})  # double click / retry
    assert again.ok and again.data["appointment_id"] == first.data["appointment_id"]
    assert again.data.get("replayed") is True and _count(api_engine) == before + 1
    with make_session_factory(api_engine)() as db:
        assert db.scalar(select(AuditLog).where(AuditLog.action == "mcp.confirm")) is not None


def test_confirmation_tokens_cannot_be_forged_shared_or_reused_late(
    server_for: ServerFor, clock: MutableClock, api_engine: Engine
) -> None:
    s = server_for(PATIENT)
    opt = _options(s)[0]
    prev = call(s, "preview_booking", {"doctor_id": did("D5"), "slot_ids": opt["slot_ids"]})
    token = prev.data["confirmation_token"]
    body, sig = token.split(".")
    assert call(s, "confirm", {"confirmation_token": body + ".AAAA"}).denied == (
        "invalid_confirmation"
    )
    assert call(s, "confirm", {"confirmation_token": "garbage"}).denied == "invalid_confirmation"
    other = server_for(patient_email("P011"))  # another patient replays the token
    assert call(other, "confirm", {"confirmation_token": token}).denied == "invalid_confirmation"
    clock.advance(timedelta(minutes=11))
    assert call(s, "confirm", {"confirmation_token": token}).denied == "confirmation_expired"
    assert sig  # (the signature part exists)


def test_cannot_preview_for_someone_else(server_for: ServerFor) -> None:
    s = server_for(PATIENT)
    opt = _options(s)[0]
    r = call(
        s,
        "preview_booking",
        {"doctor_id": did("D5"), "slot_ids": opt["slot_ids"], "patient_id": pid("P011")},
    )
    assert not r.ok and r.error == "patient_not_found"
    r = call(s, "preview_booking", {"doctor_id": did("D2"), "slot_ids": opt["slot_ids"]})
    assert r.denied == "slot_not_found"  # those slots belong to another doctor
    desk = call(
        server_for(FRONTDESK), "preview_booking", {"doctor_id": did("D5"), "slot_ids": ["x"]}
    )
    assert desk.denied == "patient_required"


def test_reschedule_and_cancel_through_preview(server_for: ServerFor, api_engine: Engine) -> None:
    s = server_for(PATIENT)
    opts = _options(s)
    booked = call(
        s,
        "confirm",
        {
            "confirmation_token": call(
                s, "preview_booking", {"doctor_id": did("D5"), "slot_ids": opts[0]["slot_ids"]}
            ).data["confirmation_token"]
        },
    )
    appt = booked.data["appointment_id"]
    mv = call(s, "preview_reschedule", {"appointment_id": appt, "slot_ids": opts[3]["slot_ids"]})
    assert mv.ok and mv.data["readback"]["from_local"] == opts[0]["start_local"]
    moved = call(s, "confirm", {"confirmation_token": mv.data["confirmation_token"]})
    assert moved.ok, moved.text
    cx = call(s, "preview_cancel", {"appointment_id": moved.data["appointment_id"]})
    assert cx.ok and cx.data["readback"]["action"] == "cancel"
    done = call(s, "confirm", {"confirmation_token": cx.data["confirmation_token"]})
    assert done.ok and done.data["cancelled"] is True
    other = call(server_for(patient_email("P011")), "preview_cancel", {"appointment_id": appt})
    assert not other.ok and other.error == "appointment_not_found"


def test_search_kb_cites_current_docs_or_says_it_does_not_know(server_for: ServerFor) -> None:
    s = server_for(PATIENT)
    r = call(s, "search_kb", {"query": "is there parking at the clinic"})
    assert r.ok and r.data["answerable"] and r.data["sources"][0]["n"] == 1
    assert all(src["slug"] and src["effective_date"] for src in r.data["sources"])
    r = call(s, "search_kb", {"query": "do you do hair transplant surgery"})
    assert r.ok and r.data["answerable"] is False and "don't want to guess" in r.data["message"]


def test_resources(server_for: ServerFor) -> None:
    s = server_for(PATIENT)
    assert "Dr. Kavya Nair" in read(s, "clinic://doctors")
    assert "24" in read(s, "clinic://policies/booking")  # the 24-hour rule
    assert read(s, "clinic://kb/does-not-exist").startswith("error: no current document")
    assert read(s, "clinic://policies/secret").startswith("error: no policy")


def test_assess_message_gives_the_verbatim_emergency_script(
    server_for: ServerFor, api_engine: Engine
) -> None:
    from netracare.guardrails import scripts

    r = call(server_for(PATIENT), "assess_message", {"text": "lol bleach splashed in my eye"})
    assert r.ok and r.data["level"] == "emergency" and r.data["front_desk_alerted"]
    assert scripts.EMERGENCY_CLOSING.split("{")[0].strip()[:30] in r.data["message"]
    with make_session_factory(api_engine)() as s:
        assert s.scalar(select(func.count()).select_from(TriageAlert)) >= 1


def test_visit_summary_draft_is_doctor_only_and_own_appointments(server_for: ServerFor) -> None:
    r = call(server_for(PATIENT), "draft_visit_summary", {"appointment_id": "x", "notes": "n"})
    assert r.denied == "forbidden_scope"
    r = call(
        server_for(DOCTOR_EMAILS["D5"]),
        "draft_visit_summary",
        {"appointment_id": "not-mine", "notes": "Routine review."},
    )
    assert not r.ok and r.error and "not_found" in r.error


def test_front_desk_sees_pending_approvals(server_for: ServerFor) -> None:
    r = call(server_for(FRONTDESK), "list_pending_approvals")
    assert r.ok and isinstance(r.data["approvals"], list)


def test_today_is_frozen() -> None:
    assert date(2026, 11, 12).weekday() == 3  # Thursday: Dr. Nair has no Thursday clinic
