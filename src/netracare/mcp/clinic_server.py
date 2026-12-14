"""The clinic MCP server (Phase 6): doctors, availability, appointments, KB search, triage,
visit-summary drafts, the approval queue and (T5) lab status, as scoped MCP tools.

Every tool
- resolves the caller (`current_principal`): the bound principal in memory / stdio, the
  verified bearer over HTTP;
- goes through `McpGuard.check` (per-user rate limit, then the tool's scope; denials audited);
- acts as the caller through the same services and `AccessPolicy` as the REST API (records the
  caller can't see come back as `not_found`);
- returns `ToolOut` (`ok`, `data`, `error`, `message`), the booking tools' `ToolResult` contract.

Writes use **preview → confirm** (`confirmations.py`): no write tool takes its arguments
directly. Sessions: with `session=` (the agent's in-process gateway) the tools use the caller's
session and never commit, exactly like a direct tool call; otherwise each call has its own
session and commits on success.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ResourceNotFoundError
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.applications import Starlette

from netracare.agents.booking import tools as bt
from netracare.config import Settings
from netracare.db.models import Appointment, KbChunk, Patient, Slot
from netracare.db.session import begin_write
from netracare.domain.clock import Clock
from netracare.domain.enums import AppointmentType, Role
from netracare.errors import AppError
from netracare.guardrails import scripts
from netracare.labs import templates
from netracare.labs.service import LabPort, LabRejected, LabService, LabUnavailable
from netracare.llm.client import LLMClient
from netracare.log import get_logger
from netracare.mcp import confirmations
from netracare.mcp.auth import (
    JwtTokenVerifier,
    McpDenied,
    McpGuard,
    Principal,
    SessionFactory,
    current_principal,
)
from netracare.mcp.scopes import Scope, tools_for
from netracare.observability.tracing import traced
from netracare.rag.answer import drop_injected
from netracare.rag.retriever import RetrievalIndex
from netracare.services.access import AccessPolicy

log = get_logger(__name__)

SERVER_NAME = "netracare-clinic"
INSTRUCTIONS = (
    "NetraCare eye clinic tools. Never give medical advice, diagnoses or treatment "
    "recommendations. For any symptom text call assess_message first and, for an emergency, "
    "show its message verbatim and nothing else. Bookings: preview_*, show the read-back to "
    "the patient, and call confirm only after they say yes."
)
POLICY_SLUGS = {"booking": "policy-cancellation", "privacy": "policy-privacy"}


def _client_ref(ref: str | None) -> str | None:
    """A caller's own idempotency reference (e.g. the agent's thread + proposal): previews of
    the same booking then confirm into the same appointment, however often they are retried."""
    if ref is None:
        return None
    if not 8 <= len(ref) <= 64 or not ref.replace("-", "").replace(":", "").isalnum():
        raise McpDenied("invalid_args", "client_ref must be 8-64 letters, digits, '-' or ':'")
    return ref


class ToolOut(BaseModel):
    ok: bool
    data: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    message: str = ""
    details: dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def of(cls, r: bt.ToolResult) -> ToolOut:
        return cls(ok=r.ok, data=r.data, error=r.error, message=r.message, details=r.details)

    @classmethod
    def fail(cls, code: str, message: str) -> ToolOut:
        return cls(ok=False, error=code, message=message)


ConfirmHandler = tuple[Scope, Callable[[Session, Principal, confirmations.Confirmation], "ToolOut"]]


@dataclass
class ClinicDeps:
    session_factory: SessionFactory
    settings: Settings
    clock: Clock
    guard: McpGuard
    llm_factory: Callable[[], LLMClient | None] = lambda: None
    retrieval: Callable[[], RetrievalIndex | None] = lambda: None
    lab: Callable[[], LabPort | None] = lambda: None
    extra_tools: list[Callable[[ClinicServer], None]] = field(default_factory=list)


def _call_inputs(_self: object, tool: str, *_a: object, **k: object) -> dict[str, object]:
    return {"tool": tool, "write": bool(k.get("write"))}


def _call_outputs(out: ToolOut) -> dict[str, object]:
    return {"ok": out.ok, "error": out.error}


class ClinicServer:
    """Builds one `MCPServer`. `bound` + `session` for in-process use; neither for HTTP."""

    def __init__(
        self,
        deps: ClinicDeps,
        *,
        bound: Principal | None = None,
        session: Session | None = None,
        http: bool = False,
    ) -> None:
        self.deps = deps
        self.bound = bound
        self.shared = session
        self.extra_confirm_handlers: dict[str, ConfirmHandler] = {}
        auth: dict[str, Any] = {}
        if http:  # bearer = the user's access JWT, verified against the DB on every request
            s = deps.settings
            auth = {
                "token_verifier": JwtTokenVerifier(deps.session_factory, s, deps.clock),
                "auth": AuthSettings(
                    issuer_url=s.api_base_url,
                    resource_server_url=s.mcp_public_url,
                    validate_token_resource=False,  # the verifier checks our own JWT itself
                ),
            }
        self.mcp = MCPServer(
            SERVER_NAME, instructions=INSTRUCTIONS, middleware=[self._only_allowed_tools], **auth
        )
        self._register()
        for add in deps.extra_tools:
            add(self)

    # -- plumbing ------------------------------------------------------------------------------

    def principal(self) -> Principal:
        return current_principal(self.bound)

    @contextmanager
    def session(self, *, write: bool = False) -> Iterator[Session]:
        if self.shared is not None:
            yield self.shared
            return
        s = self.deps.session_factory()
        try:
            if write:
                begin_write(s)
            yield s
            s.commit()
        except BaseException:
            s.rollback()
            raise
        finally:
            s.close()

    def ctx(self, s: Session, principal: Principal) -> bt.ToolContext:
        return bt.ToolContext(
            s, self.deps.clock, self.deps.settings, principal.user, "mcp", self.deps.llm_factory()
        )

    @traced("mcp.server.call", tags=["mcp", "server"], inputs=_call_inputs, outputs=_call_outputs)
    def call(
        self,
        tool: str,
        fn: Callable[[Session, Principal], ToolOut],
        *,
        write: bool = False,
        scope: Scope | None = None,
    ) -> ToolOut:
        principal = self.principal()
        self.deps.guard.check(principal, tool, scope, audit_session=self.shared)
        with self.session(write=write) as s:
            try:
                out = fn(s, principal)
            except AppError as exc:
                out = ToolOut.fail(exc.code, exc.message)
            if write and out.ok:
                self.deps.guard.audit(
                    principal,
                    f"mcp.{tool}",
                    entity_type="appointment",
                    entity_id=out.data.get("appointment_id"),
                    session=s,
                )
        return out

    async def _only_allowed_tools(self, ctx: Any, call_next: Any) -> Any:
        """Hide tools the caller may not use from `tools/list` (calls are enforced anyway)."""
        result = await call_next(ctx)
        if ctx.method != "tools/list" or not isinstance(result, dict):
            return result
        try:
            allowed = set(tools_for(self.principal().scopes))
        except McpDenied:
            allowed = set()
        return {**result, "tools": [t for t in result["tools"] if t.get("name") in allowed]}

    # -- tools ---------------------------------------------------------------------------------

    def _register(self) -> None:
        m = self.mcp

        @m.tool(description="Active doctors, optionally by specialty code or (fuzzy) name.")
        def search_doctors(specialty: str | None = None, name: str | None = None) -> ToolOut:
            return self.call(
                "search_doctors",
                lambda s, p: ToolOut.of(
                    bt.search_doctors(self.ctx(s, p), specialty=specialty, name=name)
                ),
            )

        @m.tool(description="One doctor's public profile: name and specialty.")
        def get_doctor(doctor_id: str) -> ToolOut:
            def run(s: Session, p: Principal) -> ToolOut:
                docs = bt.search_doctors(self.ctx(s, p)).data["doctors"]
                hit = next((d for d in docs if d["doctor_id"] == doctor_id), None)
                if hit is None:
                    return ToolOut.fail("doctor_not_found", "doctor not found")
                return ToolOut(ok=True, data=hit)

            return self.call("get_doctor", run)

        @m.tool(description="Free appointment times (dates in the clinic's time zone).")
        def get_availability(
            from_date: date,
            to_date: date,
            doctor_id: str | None = None,
            specialty: str | None = None,
            appt_type: AppointmentType = AppointmentType.ROUTINE,
        ) -> ToolOut:
            return self.call(
                "get_availability",
                lambda s, p: ToolOut.of(
                    bt.get_availability(
                        self.ctx(s, p),
                        doctor_id=doctor_id,
                        specialty=specialty,
                        from_date=from_date,
                        to_date=to_date,
                        appt_type=appt_type,
                    )
                ),
            )

        @m.tool(
            description=(
                "Search the clinic's knowledge base (current documents only). Returns numbered "
                "sources to cite. answerable=false means: say you don't know, offer the front desk."
            )
        )
        def search_kb(query: str, k: int = 5) -> ToolOut:
            return self.call("search_kb", lambda s, p: self._search_kb(query, k))

        @m.tool(
            description=(
                "Safety triage for any patient text about symptoms. level=emergency: show "
                "`message` verbatim and nothing else. Never add advice."
            )
        )
        def assess_message(text: str) -> ToolOut:
            def run(s: Session, p: Principal) -> ToolOut:
                from netracare.services.triage_service import TriageService

                r = TriageService(s, self.deps.clock, self.deps.settings, self.deps.llm_factory())
                res = r.classify(text, actor=p.user, raise_alert=True)
                return ToolOut(
                    ok=True,
                    data={
                        "level": res.level.value,
                        "message": res.message,
                        "specialty": res.specialty_code,
                        "doctor_name": res.doctor_name,
                        "front_desk_alerted": res.alert_id is not None,
                        "is_medical_question": res.is_medical_question,
                    },
                )

            return self.call("assess_message", run, write=True)

        @m.tool(
            description=(
                "Upcoming appointments: a patient's own and linked patients'; a doctor's own "
                "schedule."
            )
        )
        def list_my_appointments(
            patient_id: str | None = None, upcoming_only: bool = True
        ) -> ToolOut:
            def run(s: Session, p: Principal) -> ToolOut:
                if p.user.role is Role.DOCTOR:
                    return self._doctor_schedule(s, p)
                return ToolOut.of(
                    bt.get_my_appointments(
                        self.ctx(s, p), patient_id=patient_id, upcoming_only=upcoming_only
                    )
                )

            return self.call("list_my_appointments", run)

        @m.tool(
            description=(
                "Preview a booking (writes nothing). Show `readback` to the patient; if they "
                "say yes, call confirm(confirmation_token)."
            )
        )
        def preview_booking(
            doctor_id: str,
            slot_ids: list[str],
            patient_id: str | None = None,
            appt_type: AppointmentType = AppointmentType.ROUTINE,
            reason: str | None = None,
            client_ref: str | None = None,
        ) -> ToolOut:
            def run(s: Session, p: Principal) -> ToolOut:
                pid = self._patient_for(s, p, patient_id)
                slots = self._slots(s, doctor_id, slot_ids)
                reasons = self._approval_reasons(s, p, pid, appt_type, slots[0].start_utc, False)
                args = {
                    "patient_id": pid,
                    "doctor_id": doctor_id,
                    "slot_ids": list(slot_ids),
                    "appt_type": appt_type.value,
                    "reason": reason,
                    "client_ref": _client_ref(client_ref),
                }
                readback = {
                    "action": "book",
                    "patient": self._patient_name(s, p, pid),
                    **bt._doctor_info(s, doctor_id),
                    "start_local": slots[0].start_utc.astimezone(self.deps.settings.tz).isoformat(),
                    "end_local": slots[-1].end_utc.astimezone(self.deps.settings.tz).isoformat(),
                    "needs_approval": bool(reasons),
                    "approval_reasons": reasons,
                }
                return self._issue(p, "book", args, readback)

            return self.call("preview_booking", run)

        @m.tool(description="Preview moving an appointment (writes nothing); then confirm.")
        def preview_reschedule(
            appointment_id: str,
            slot_ids: list[str],
            reason: str | None = None,
            client_ref: str | None = None,
        ) -> ToolOut:
            def run(s: Session, p: Principal) -> ToolOut:
                appt = AccessPolicy(s).get_appointment_for_view(p.user, appointment_id)
                slots = self._slots(s, appt.doctor_id, slot_ids)
                reasons = self._approval_reasons(
                    s, p, appt.patient_id, appt.type, slots[0].start_utc, True
                )
                args: dict[str, Any] = {
                    "appointment_id": appointment_id,
                    "slot_ids": list(slot_ids),
                    "reason": reason,
                    "client_ref": _client_ref(client_ref),
                }
                readback = {
                    "action": "reschedule",
                    "patient": self._patient_name(s, p, appt.patient_id),
                    **bt._doctor_info(s, appt.doctor_id),
                    "from_local": appt.start_utc.astimezone(self.deps.settings.tz).isoformat(),
                    "start_local": slots[0].start_utc.astimezone(self.deps.settings.tz).isoformat(),
                    "needs_approval": bool(reasons),
                    "approval_reasons": reasons,
                }
                return self._issue(p, "reschedule", args, readback)

            return self.call("preview_reschedule", run)

        @m.tool(description="Preview cancelling an appointment (writes nothing); then confirm.")
        def preview_cancel(appointment_id: str, reason: str | None = None) -> ToolOut:
            def run(s: Session, p: Principal) -> ToolOut:
                appt = AccessPolicy(s).get_appointment_for_view(p.user, appointment_id)
                readback = {
                    "action": "cancel",
                    "patient": self._patient_name(s, p, appt.patient_id),
                    **bt._doctor_info(s, appt.doctor_id),
                    "start_local": appt.start_utc.astimezone(self.deps.settings.tz).isoformat(),
                }
                args = {"appointment_id": appointment_id, "reason": reason}
                return self._issue(p, "cancel", args, readback)

            return self.call("preview_cancel", run)

        @m.tool(
            description=(
                "Perform exactly what a preview_* call showed. Only after the patient said yes."
            )
        )
        def confirm(confirmation_token: str) -> ToolOut:
            p = self.principal()
            try:
                c = confirmations.verify(
                    self.deps.settings,
                    self.deps.clock.now_utc(),
                    confirmation_token,
                    user_id=p.user.id,
                )
            except confirmations.ConfirmationError as exc:
                self.deps.guard.audit(p, "mcp.confirm.denied", reason=exc.code, session=self.shared)
                raise McpDenied(exc.code, str(exc)) from None
            handler = self._confirm_handlers().get(c.action)
            if handler is None:  # pragma: no cover - only previews issue tokens
                raise McpDenied("invalid_confirmation", "unknown action")
            scope, run = handler
            return self.call("confirm", lambda s, pr: run(s, pr, c), write=True, scope=scope)

        @m.tool(description="Pending approval requests (front desk). Deciding stays in the UI.")
        def list_pending_approvals() -> ToolOut:
            def run(s: Session, p: Principal) -> ToolOut:
                from netracare.services.approval_service import ApprovalService

                views = ApprovalService(s, self.deps.clock, self.deps.settings).list()
                tz = self.deps.settings.tz
                items = [
                    {
                        "request_id": v.request.id,
                        "kind": v.request.kind.value,
                        "reasons": list(v.request.reasons),
                        "appointment_id": v.appointment.id,
                        "start_local": v.appointment.start_utc.astimezone(tz).isoformat(),
                        **bt._doctor_info(s, v.appointment.doctor_id),
                        "is_overdue": v.is_overdue,
                    }
                    for v in views
                ]
                return ToolOut(ok=True, data={"approvals": items})

            return self.call("list_pending_approvals", run)

        @m.tool(
            description=(
                "Draft a patient-friendly visit summary from the doctor's notes for one of "
                "the doctor's own appointments. A draft only: the doctor approves it in the UI."
            )
        )
        def draft_visit_summary(appointment_id: str, notes: str) -> ToolOut:
            def run(s: Session, p: Principal) -> ToolOut:
                from netracare.services.visit_summary_service import VisitSummaryService

                svc = VisitSummaryService(
                    s, self.deps.clock, self.deps.settings, self.deps.llm_factory()
                )
                v = svc.create_draft(p.user, appointment_id, notes)
                data = {
                    "appointment_id": v.appointment_id,
                    "status": v.status.value,
                    "draft": v.draft,
                    "needs_attention": list(v.needs_attention),
                }
                return ToolOut(ok=True, data=data)

            return self.call("draft_visit_summary", run, write=True)

        @m.tool(
            description=(
                "Lab tests and their status (statuses only: never results). Without order_id, "
                "all of the caller's visible orders. Relay `message` as is; never interpret."
            )
        )
        def get_lab_status(order_id: str | None = None) -> ToolOut:
            def run(s: Session, p: Principal) -> ToolOut:
                svc = LabService(s, self.deps.clock, self.deps.settings, self.deps.lab())
                views = [svc.status(p.user, order_id)] if order_id else svc.orders_for(p.user)
                return ToolOut(ok=True, data={"orders": [self._lab_item(svc, v) for v in views]})

            return self.call("get_lab_status", run)

        @m.tool(
            description=(
                "Preview a sample pickup (writes nothing). Without window_start: the offered "
                "windows. With one: the read-back and a confirmation_token for confirm()."
            )
        )
        def preview_lab_pickup(order_id: str, window_start: datetime | None = None) -> ToolOut:
            def run(s: Session, p: Principal) -> ToolOut:
                svc = LabService(s, self.deps.clock, self.deps.settings, self.deps.lab())
                order = svc.get(p.user, order_id)
                try:
                    windows = svc.pickup_windows(p.user, order_id)
                except LabUnavailable:
                    return ToolOut.fail("lab_unavailable", templates.LAB_DOWN)
                except LabRejected as exc:
                    return ToolOut.fail(exc.code, "no pickup is needed for this test")
                tz = self.deps.settings.tz
                if window_start is None:
                    return ToolOut(
                        ok=True, data={"windows": [w.astimezone(tz).isoformat() for w in windows]}
                    )
                chosen = window_start if window_start.tzinfo else window_start.replace(tzinfo=tz)
                if chosen not in windows:
                    return ToolOut.fail("window_unavailable", "pick one of the offered windows")
                readback = {
                    "action": "lab_pickup",
                    "test_name": order.test_name,
                    "window_start": chosen.astimezone(tz).isoformat(),
                    "window_hours": 2,
                }
                args = {"order_id": order_id, "window_start": chosen.isoformat()}
                return self._issue(p, "lab_pickup", args, readback)

            return self.call("preview_lab_pickup", run)

        # -- resources ---------------------------------------------------------------------

        @m.resource("clinic://doctors", mime_type="application/json")
        def doctors() -> str:
            out = search_doctors()
            return json.dumps(out.data.get("doctors", []))

        @m.resource("clinic://kb/{slug}", mime_type="text/markdown")
        def kb_doc(slug: str) -> str:
            return self._kb_text(slug)

        @m.resource("clinic://policies/{name}", mime_type="text/markdown")
        def policy(name: str) -> str:
            slug = POLICY_SLUGS.get(name)
            if slug is None:
                raise ResourceNotFoundError(f"no policy {name!r}")
            return self._kb_text(slug)

    # -- helpers -------------------------------------------------------------------------------

    def _search_kb(self, query: str, k: int) -> ToolOut:
        index = self.deps.retrieval()
        if index is None:
            return ToolOut.fail("kb_unavailable", "the knowledge base is not available")
        res = index.retrieve(query, k=max(1, min(k, 10)))
        if not res.chunks or res.confidence < self.deps.settings.rag_min_confidence:
            return ToolOut(
                ok=True,
                data={"answerable": False, "message": scripts.LOW_CONFIDENCE, "sources": []},
            )
        sources = [
            {
                "n": i,
                "slug": c.chunk.slug,
                "title": c.chunk.title,
                "section": c.chunk.heading_path,
                "effective_date": c.chunk.effective_date.isoformat(),
                "text": drop_injected(c.chunk.text)[:1500],
            }
            for i, c in enumerate(res.chunks, start=1)
            if c.chunk.is_current
        ]
        return ToolOut(ok=True, data={"answerable": True, "sources": sources})

    def _kb_text(self, slug: str) -> str:
        p = self.principal()
        self.deps.guard.check(p, "search_kb", audit_session=self.shared)
        with self.session() as s:
            rows = list(
                s.scalars(
                    select(KbChunk)
                    .where(KbChunk.slug == slug, KbChunk.is_current)
                    .order_by(KbChunk.ordinal)
                )
            )
        if not rows:
            raise ResourceNotFoundError(f"no current document {slug!r}")
        return "\n\n".join(drop_injected(r.text) for r in rows)

    def _doctor_schedule(self, s: Session, p: Principal) -> ToolOut:
        if not p.user.doctor_id:
            return ToolOut(ok=True, data={"appointments": []})
        rows = s.scalars(
            select(Appointment)
            .where(
                Appointment.doctor_id == p.user.doctor_id,
                Appointment.status.in_(bt.ACTIVE),
                Appointment.start_utc > self.deps.clock.now_utc(),
            )
            .order_by(Appointment.start_utc)
            .limit(20)
        )
        items = []
        for a in rows:
            name = s.scalar(select(Patient.full_name).where(Patient.id == a.patient_id))
            items.append({**bt.appointment_data(a, self.deps.settings), "patient_name": name})
        return ToolOut(ok=True, data={"appointments": items})

    def _patient_for(self, s: Session, p: Principal, patient_id: str | None) -> str:
        if patient_id:
            AccessPolicy(s).get_patient_for_view(p.user, patient_id)  # not_found otherwise
            return patient_id
        own = sorted(AccessPolicy(s).patient_ids_for(p.user))
        if len(own) == 1:
            return own[0]
        raise McpDenied("patient_required", "say which patient this booking is for (patient_id)")

    def _patient_name(self, s: Session, p: Principal, patient_id: str) -> str:
        return AccessPolicy(s).get_patient_for_view(p.user, patient_id).full_name

    def _slots(self, s: Session, doctor_id: str, slot_ids: list[str]) -> list[Slot]:
        if not slot_ids or len(slot_ids) > 4:
            raise McpDenied("invalid_args", "give 1 to 4 slot_ids from get_availability")
        rows = {x.id: x for x in s.scalars(select(Slot).where(Slot.id.in_(slot_ids)))}
        if len(rows) != len(set(slot_ids)) or any(r.doctor_id != doctor_id for r in rows.values()):
            raise McpDenied("slot_not_found", "those times are not available for that doctor")
        return sorted(rows.values(), key=lambda x: x.start_utc)

    def _approval_reasons(
        self,
        s: Session,
        p: Principal,
        patient_id: str,
        appt_type: AppointmentType,
        start: Any,
        is_change: bool,
    ) -> list[str]:
        from netracare.services.booking_service import BookingService

        svc = BookingService(s, self.deps.clock, self.deps.settings, None)
        return svc.preview_approval(p.user, patient_id, appt_type, start, is_change=is_change)

    def _lab_item(self, svc: LabService, v: Any) -> dict[str, Any]:
        """Whitelisted fields + the template sentence. Never the lab's notes or any value."""
        tz = self.deps.settings.tz
        return {
            "order_id": v.order_id,
            "test_name": v.test_name,
            "doctor_name": v.doctor_name,
            "status": v.status.value,
            "pickup_window_start": (
                v.pickup_window_start.astimezone(tz).isoformat() if v.pickup_window_start else None
            ),
            "stale": v.stale,
            "message": svc.reply(v),
        }

    def _issue(
        self, p: Principal, action: str, args: dict[str, Any], readback: dict[str, Any]
    ) -> ToolOut:
        token, _ = confirmations.issue(
            self.deps.settings,
            self.deps.clock.now_utc(),
            action=action,
            args=args,
            user_id=p.user.id,
        )
        data = {
            "readback": readback,
            "confirmation_token": token,
            "expires_in_s": self.deps.settings.mcp_confirm_ttl_s,
        }
        return ToolOut(ok=True, data=data)

    def _confirm_handlers(self) -> dict[str, ConfirmHandler]:
        def book(s: Session, p: Principal, c: confirmations.Confirmation) -> ToolOut:
            a = c.args
            return ToolOut.of(
                bt.book_appointment(
                    self.ctx(s, p),
                    patient_id=a["patient_id"],
                    doctor_id=a["doctor_id"],
                    slot_ids=a["slot_ids"],
                    appt_type=a["appt_type"],
                    reason=a.get("reason"),
                    proposal_id=a.get("client_ref") or c.jti,
                )
            )

        def reschedule(s: Session, p: Principal, c: confirmations.Confirmation) -> ToolOut:
            a = c.args
            return ToolOut.of(
                bt.reschedule_appointment(
                    self.ctx(s, p),
                    appointment_id=a["appointment_id"],
                    slot_ids=a["slot_ids"],
                    reason=a.get("reason"),
                    proposal_id=a.get("client_ref") or c.jti,
                )
            )

        def cancel(s: Session, p: Principal, c: confirmations.Confirmation) -> ToolOut:
            a = c.args
            return ToolOut.of(
                bt.cancel_appointment(
                    self.ctx(s, p), appointment_id=a["appointment_id"], reason=a.get("reason")
                )
            )

        def lab_pickup(s: Session, p: Principal, c: confirmations.Confirmation) -> ToolOut:
            svc = LabService(s, self.deps.clock, self.deps.settings, self.deps.lab())
            window = datetime.fromisoformat(str(c.args["window_start"]))
            try:
                v = svc.schedule_pickup(p.user, str(c.args["order_id"]), window)
            except LabUnavailable:
                return ToolOut.fail("lab_unavailable", templates.LAB_DOWN)
            except LabRejected as exc:
                return ToolOut.fail(exc.code, "the lab could not book that time; preview again")
            return ToolOut(ok=True, data=self._lab_item(svc, v))

        handlers: dict[str, ConfirmHandler] = {
            "lab_pickup": (Scope.LABS_PICKUP, lab_pickup),
            "book": (Scope.BOOKING_WRITE, book),
            "reschedule": (Scope.BOOKING_WRITE, reschedule),
            "cancel": (Scope.BOOKING_WRITE, cancel),
        }
        handlers.update(self.extra_confirm_handlers)
        return handlers


def build_clinic_server(
    deps: ClinicDeps, *, bound: Principal | None = None, session: Session | None = None
) -> MCPServer:
    """In-process (`bound` + optionally the caller's `session`) or stdio (`bound`)."""
    return ClinicServer(deps, bound=bound, session=session).mcp


def build_clinic_http_app(deps: ClinicDeps) -> tuple[MCPServer, Starlette]:
    """The streamable-HTTP app served at `/mcp` (bearer auth, DNS-rebinding protection on)."""
    from mcp.server.transport_security import TransportSecuritySettings

    server = ClinicServer(deps, http=True).mcp
    app = server.streamable_http_app(
        json_response=True,
        stateless_http=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=list(deps.settings.mcp_allowed_hosts),
            allowed_origins=[],
        ),
    )
    return server, app


def registered_tools(server: MCPServer) -> set[str]:
    """Names the server exposes (for consistency checks against `TOOL_SCOPES`)."""
    import anyio

    async def names() -> set[str]:
        return {t.name for t in await server.list_tools()}

    return anyio.run(names)
