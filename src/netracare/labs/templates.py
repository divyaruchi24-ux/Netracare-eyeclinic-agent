"""Fixed texts for everything the assistant says about labs. Replies are these templates filled
from whitelisted fields (test name, status, dates, doctor), never generated text and never the
lab's own words, so a result can't be relayed or interpreted by accident."""

from __future__ import annotations

from netracare.domain.enums import LabOrderStatus

STATUS_REPLIES: dict[LabOrderStatus, str] = {
    LabOrderStatus.ORDERED: (
        "Your **{test}** test has been ordered by {doctor}. The lab collects samples from home: "
        "would you like me to schedule a pickup?"
    ),
    LabOrderStatus.SAMPLE_SCHEDULED: (
        "Your sample pickup for **{test}** is booked for **{pickup}**. The lab will call before "
        "they arrive."
    ),
    LabOrderStatus.SAMPLE_COLLECTED: (
        "The lab has your sample for **{test}**. We'll let you know as soon as the report is ready."
    ),
    LabOrderStatus.PROCESSING: (
        "Your **{test}** sample is being processed at the lab. We'll let you know as soon as the "
        "report is ready."
    ),
    LabOrderStatus.REPORT_READY: (
        "Your lab report for **{test}** is ready. **{doctor}** will review it with you, and we'll "
        "contact you about next steps."
    ),
    LabOrderStatus.CANCELLED: (
        "Your **{test}** order was cancelled. If that's unexpected, the front desk can help."
    ),
}

NO_ORDERS = (
    "I don't see any lab tests on your record. The front desk can check if you expected one."
)
SIGN_IN = "Please sign in so I can look up your lab tests."
LAB_DOWN = (
    "I can't reach the lab right now. The front desk can check for you — would you like me to "
    "connect you?"
)
STALE_SUFFIX = " (This is the last status we have; the lab couldn't be reached just now.)"
INTERPRETATION = (
    "I can't interpret lab results. **{doctor}** will go through your report with you and explain "
    "what it means."
)
WHICH_ORDER = "Which test do you mean? {options}"
PICKUP_OPTIONS = (
    "The lab can collect the sample for **{test}** at one of these times (2-hour window):\n"
    "{windows}\nWhich one suits you?"
)
PICKUP_READBACK = "Book a sample pickup for **{test}** on **{window}**? Reply **yes** to confirm."
PICKUP_DONE = "Done: the sample pickup for **{test}** is booked for **{window}**."
PICKUP_NOT_NEEDED = "No pickup is needed for **{test}**: {status_reply}"
PICKUP_DECLINED = "No problem, I haven't booked a pickup."

# Notification outbox (patient channel); the doctor sees ready reports on their worklist.
NOTIFY_REPORT_READY = "lab_report_ready"
NOTIFY_PICKUP_SCHEDULED = "lab_pickup_scheduled"


def status_reply(status: LabOrderStatus, *, test: str, doctor: str, pickup: str = "") -> str:
    return STATUS_REPLIES[status].format(test=test, doctor=doctor, pickup=pickup or "the slot")
