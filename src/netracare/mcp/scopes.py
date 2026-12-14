"""Least-privilege scopes for the MCP servers (Phase 6, understanding §4.2).

A scope decides which *tools* a role may call; *which records* a caller may touch inside a tool
is still decided by `AccessPolicy`, exactly as for the REST API. `TOOL_SCOPES` is the single
source of truth: the server enforces it on every call and hides out-of-scope tools from
`tools/list`, and the skill registry checks skills against it.
"""

from __future__ import annotations

from enum import StrEnum

from netracare.domain.enums import Role


class Scope(StrEnum):
    DIRECTORY = "clinic:directory"
    AVAILABILITY = "clinic:availability"
    KB = "clinic:kb"
    TRIAGE = "clinic:triage"
    APPOINTMENTS_READ = "appointments:read"
    BOOKING_WRITE = "booking:write"
    APPROVALS_READ = "approvals:read"
    VISIT_SUMMARY_DRAFT = "visit_summary:draft"
    LABS_READ = "labs:read"
    LABS_PICKUP = "labs:pickup"


class LabScope(StrEnum):
    """Scopes on the partner lab's server. The clinic is never granted `RESULTS_READ`."""

    ORDERS_READ = "lab:orders:read"
    PICKUP_WRITE = "lab:pickup:write"
    RESULTS_READ = "lab:results:read"


_EVERYONE = {Scope.DIRECTORY, Scope.AVAILABILITY, Scope.KB, Scope.TRIAGE}

ROLE_SCOPES: dict[Role, frozenset[Scope]] = {
    Role.PATIENT: frozenset(
        _EVERYONE
        | {Scope.APPOINTMENTS_READ, Scope.BOOKING_WRITE, Scope.LABS_READ, Scope.LABS_PICKUP}
    ),
    Role.FRONT_DESK: frozenset(
        _EVERYONE | {Scope.BOOKING_WRITE, Scope.APPROVALS_READ, Scope.LABS_READ, Scope.LABS_PICKUP}
    ),
    Role.DOCTOR: frozenset(
        _EVERYONE | {Scope.APPOINTMENTS_READ, Scope.VISIT_SUMMARY_DRAFT, Scope.LABS_READ}
    ),
    # Admins manage users and settings in the UI; over MCP they only read the public surface
    # and the approval queue. Approving stays a human action in the UI (HITL).
    Role.ADMIN: frozenset(_EVERYONE | {Scope.APPROVALS_READ}),
}

LAB_CLIENT_SCOPES: frozenset[LabScope] = frozenset({LabScope.ORDERS_READ, LabScope.PICKUP_WRITE})

TOOL_SCOPES: dict[str, Scope] = {
    "search_doctors": Scope.DIRECTORY,
    "get_doctor": Scope.DIRECTORY,
    "get_availability": Scope.AVAILABILITY,
    "search_kb": Scope.KB,
    "assess_message": Scope.TRIAGE,
    "list_my_appointments": Scope.APPOINTMENTS_READ,
    "preview_booking": Scope.BOOKING_WRITE,
    "preview_reschedule": Scope.BOOKING_WRITE,
    "preview_cancel": Scope.BOOKING_WRITE,
    "confirm": Scope.BOOKING_WRITE,
    "list_pending_approvals": Scope.APPROVALS_READ,
    "draft_visit_summary": Scope.VISIT_SUMMARY_DRAFT,
    "get_lab_status": Scope.LABS_READ,
    "preview_lab_pickup": Scope.LABS_PICKUP,
}

LAB_TOOL_SCOPES: dict[str, LabScope] = {
    "get_order_status": LabScope.ORDERS_READ,
    "list_report_events": LabScope.ORDERS_READ,
    "list_pickup_windows": LabScope.ORDERS_READ,
    "schedule_sample_pickup": LabScope.PICKUP_WRITE,
    "get_report_values": LabScope.RESULTS_READ,
}


def scopes_for(role: Role) -> frozenset[Scope]:
    return ROLE_SCOPES.get(role, frozenset())


def tools_for(scopes: frozenset[str] | frozenset[Scope]) -> list[str]:
    granted = {str(s) for s in scopes}
    return sorted(t for t, s in TOOL_SCOPES.items() if str(s) in granted)
