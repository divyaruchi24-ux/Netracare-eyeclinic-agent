"""Domain enumerations."""

from __future__ import annotations

from enum import StrEnum


class Role(StrEnum):
    PATIENT = "patient"
    FRONT_DESK = "front_desk"
    DOCTOR = "doctor"
    ADMIN = "admin"


class AppointmentStatus(StrEnum):
    REQUESTED = "requested"
    PENDING_APPROVAL = "pending_approval"
    CONFIRMED = "confirmed"
    CHECKED_IN = "checked_in"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    REJECTED = "rejected"
    NO_SHOW = "no_show"
    RESCHEDULED = "rescheduled"


ACTIVE_STATUSES: frozenset[AppointmentStatus] = frozenset(
    {
        AppointmentStatus.REQUESTED,
        AppointmentStatus.PENDING_APPROVAL,
        AppointmentStatus.CONFIRMED,
        AppointmentStatus.CHECKED_IN,
    }
)
TERMINAL_STATUSES: frozenset[AppointmentStatus] = frozenset(
    set(AppointmentStatus) - ACTIVE_STATUSES
)


class AppointmentEvent(StrEnum):
    SUBMIT_FOR_APPROVAL = "submit_for_approval"
    AUTO_CONFIRM = "auto_confirm"
    APPROVE = "approve"
    REJECT = "reject"
    CANCEL = "cancel"
    RESCHEDULE = "reschedule"
    CHECK_IN = "check_in"
    MARK_NO_SHOW = "mark_no_show"
    COMPLETE = "complete"


class AppointmentType(StrEnum):
    ROUTINE = "routine"
    FOLLOW_UP = "follow_up"
    NEW_PATIENT = "new_patient"
    SURGERY_CONSULT = "surgery_consult"

    @property
    def duration_minutes(self) -> int:
        return 30 if self in (AppointmentType.NEW_PATIENT, AppointmentType.SURGERY_CONSULT) else 15


class SlotStatus(StrEnum):
    OPEN = "open"
    BLOCKED = "blocked"


class DocType(StrEnum):
    DOCTOR_BIO = "doctor_bio"
    PROCEDURE_FAQ = "procedure_faq"
    PRICE_LIST = "price_list"
    INSURANCE = "insurance"
    PREP_INSTRUCTIONS = "prep_instructions"
    POLICY = "policy"
    GENERAL_FAQ = "general_faq"


class ActorType(StrEnum):
    USER = "user"
    AGENT = "agent"
    SYSTEM = "system"


class RedFlagLevel(StrEnum):
    EMERGENCY = "emergency"
    URGENT = "urgent"
    ROUTINE = "routine"
    NON_CLINICAL = "non_clinical"

    def severity(self) -> int:
        """Ordering for "most severe wins": non_clinical 0 < routine 1 < urgent 2 < emergency 3."""
        return _SEVERITY[self]

    def escalate(self) -> RedFlagLevel:
        """One level more severe (emergency stays emergency)."""
        return _BY_SEVERITY[min(self.severity() + 1, 3)]

    @staticmethod
    def most_severe(*levels: RedFlagLevel) -> RedFlagLevel:
        return max(levels, key=lambda lv: lv.severity())


_SEVERITY: dict[RedFlagLevel, int] = {
    RedFlagLevel.NON_CLINICAL: 0,
    RedFlagLevel.ROUTINE: 1,
    RedFlagLevel.URGENT: 2,
    RedFlagLevel.EMERGENCY: 3,
}
_BY_SEVERITY: dict[int, RedFlagLevel] = {v: k for k, v in _SEVERITY.items()}

TriageLevel = RedFlagLevel


class ApprovalReason(StrEnum):
    WITHIN_24H_CHANGE = "within_24h_change"
    NEW_PATIENT_SURGERY_CONSULT = "new_patient_surgery_consult"
    GUARDIAN_BOOKING_MINOR = "guardian_booking_minor"
    POST_RED_FLAG = "post_red_flag"
    NO_SHOW_FLAGGED = "no_show_flagged"


class NotificationChannel(StrEnum):
    SMS = "sms"
    EMAIL = "email"


class NotificationStatus(StrEnum):
    QUEUED = "queued"
    SENT = "sent"
    FAILED = "failed"


class ApprovalKind(StrEnum):
    NEW_BOOKING = "new_booking"
    RESCHEDULE = "reschedule"
    CANCEL = "cancel"


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    WITHDRAWN = "withdrawn"


class AlertStatus(StrEnum):
    OPEN = "open"
    ACKNOWLEDGED = "acknowledged"
    RESOLVED = "resolved"


class SummaryStatus(StrEnum):
    DRAFT = "draft"
    APPROVED = "approved"
    DISCARDED = "discarded"


class LLMCallStatus(StrEnum):
    OK = "ok"
    ERROR = "error"
    BUDGET_BLOCKED = "budget_blocked"
    INVALID_OUTPUT = "invalid_output"


class ChatIntent(StrEnum):
    FAQ_RAG = "faq_rag"
    DOCTOR_LOOKUP = "doctor_lookup"
    PRICING = "pricing"
    BOOKING = "booking"
    MEDICAL_QUESTION = "medical_question"
    EMERGENCY = "emergency"
    HUMAN_HANDOFF = "human_handoff"
    CHIT_CHAT = "chit_chat"
    OFF_TOPIC = "off_topic"
    CLARIFY = "clarify"
    LAB_STATUS = "lab_status"  # Phase 6: rules + templates only (never the LLM router)


class ChatRole(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"


class ChatSessionStatus(StrEnum):
    ACTIVE = "active"
    ENDED = "ended"
    HANDOFF = "handoff"


class HandoffStatus(StrEnum):
    OPEN = "open"
    CLAIMED = "claimed"
    CLOSED = "closed"


class HandoffReason(StrEnum):
    USER_REQUEST = "user_request"
    LOW_CONFIDENCE = "low_confidence"
    ROUTER_UNCERTAIN = "router_uncertain"
    FRUSTRATION = "frustration"
    SPAM = "spam"
    BUDGET = "budget"


class BookingAction(StrEnum):
    BOOK = "book"
    RESCHEDULE = "reschedule"
    CANCEL = "cancel"
    LIST = "list"
    NONE = "none"


class AgentStep(StrEnum):
    COLLECT = "collect"
    PROPOSE = "propose"
    READBACK = "readback"
    AWAITING_STAFF = "awaiting_staff"
    DONE = "done"
    ABORTED = "aborted"
    PAUSED_SAFETY = "paused_safety"
    EXPIRED = "expired"


class AgentTurnKind(StrEnum):
    QUESTION = "question"
    OPTIONS = "options"
    READBACK = "readback"
    CONFIRMED = "confirmed"
    PENDING = "pending"
    DECIDED = "decided"
    INFO = "info"
    ERROR = "error"


class LabOrderStatus(StrEnum):
    """Where a partner-lab order is. The clinic stores statuses and dates only: never values."""

    ORDERED = "ordered"
    SAMPLE_SCHEDULED = "sample_scheduled"
    SAMPLE_COLLECTED = "sample_collected"
    PROCESSING = "processing"
    REPORT_READY = "report_ready"
    CANCELLED = "cancelled"


class WaitlistStatus(StrEnum):
    """Phase 7 #5: a patient waiting for an earlier/any slot; staff offer, patient accepts."""

    WAITING = "waiting"
    OFFERED = "offered"
    BOOKED = "booked"
    CANCELLED = "cancelled"
