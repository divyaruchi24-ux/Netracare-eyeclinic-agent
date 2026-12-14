"""Lab questions in the patient chat (Phase 6, Q3): status and sample pickups.

Deterministic on purpose: the layer-1 rules spot lab-status and pickup requests, and every reply
is a template from `labs/templates.py` filled with whitelisted fields. No LLM, no lab text, no
interpretation. A pickup goes options → read-back → explicit "yes" (the booking agent's own
`is_explicit_yes`), with its state in the chat session's pending slot:

    {"kind": "lab_pickup", "stage": "order" | "window" | "confirm", ...}
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from netracare.agents.booking.confirm import is_explicit_yes, is_no, is_stop
from netracare.config import Settings
from netracare.domain.actor import CurrentUser
from netracare.domain.clock import Clock
from netracare.domain.enums import LabOrderStatus, Role
from netracare.labs import templates
from netracare.labs.service import (
    LabPort,
    LabRejected,
    LabService,
    LabUnavailable,
    OrderView,
)

PENDING_KIND = "lab_pickup"
_ORDINALS = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "last": -1}
_NEEDS_PICKUP = (LabOrderStatus.ORDERED, LabOrderStatus.SAMPLE_SCHEDULED)


@dataclass
class LabReply:
    text: str
    pending: dict[str, Any] | None = None  # the next pickup stage, or None
    done: bool = False  # a pickup was booked (a write happened)


def is_lab_pending(pending: dict[str, Any] | None) -> bool:
    return bool(pending and pending.get("kind") == PENDING_KIND)


def _mentions(text: str, test_name: str) -> bool:
    """Does the message name this test? ("HbA1c (glycated haemoglobin)" -> "hba1c")."""
    words = re.findall(r"[a-z0-9]{3,}", test_name.lower())
    t = text.lower()
    return bool(words) and any(re.search(rf"\b{re.escape(w)}\b", t) for w in words[:2])


def _choice(text: str, n: int) -> int | None:
    """1-based option the user picked ("2", "the second one", "option 3"), else None."""
    t = text.lower()
    m = re.search(r"\b([1-9])\b", t)
    if m and 1 <= int(m.group(1)) <= n:
        return int(m.group(1))
    for word, i in _ORDINALS.items():
        if re.search(rf"\b{word}\b", t):
            return n if i == -1 else (i if i <= n else None)
    return None


class LabChat:
    def __init__(
        self, session: Session, clock: Clock, settings: Settings, lab: LabPort | None
    ) -> None:
        self.settings = settings
        self.svc = LabService(session, clock, settings, lab)

    def _local(self, dt: datetime) -> str:
        return dt.astimezone(self.settings.tz).strftime("%a %d %b, %H:%M")

    # -- status -------------------------------------------------------------------------------

    def status(self, actor: CurrentUser | None, *, wants_pickup: bool) -> LabReply:
        if actor is None or actor.role is not Role.PATIENT:
            return LabReply(templates.SIGN_IN)
        orders = self.svc.orders_for(actor)
        if not orders:
            return LabReply(templates.NO_ORDERS)
        if wants_pickup:
            return self._start_pickup(actor, orders)
        lines = []
        for o in orders[:5]:
            try:
                view = self.svc.status(actor, o.order_id)
            except LabUnavailable:  # pragma: no cover - status() already degrades to stale
                view = o
            lines.append(self.svc.reply(view))
        return LabReply("\n\n".join(lines))

    def interpretation(self, actor: CurrentUser | None, text: str = "") -> str | None:
        """For a result-interpretation request: whose doctor will explain the report (the test
        the patient named, else a ready report, else the latest order)."""
        if actor is None or actor.role is not Role.PATIENT:
            return None
        orders = self.svc.orders_for(actor)
        if not orders:
            return None
        named = [o for o in orders if _mentions(text, o.test_name)]
        ready = [o for o in orders if o.status is LabOrderStatus.REPORT_READY]
        return templates.INTERPRETATION.format(doctor=(named or ready or orders)[0].doctor_name)

    # -- pickups ------------------------------------------------------------------------------

    def _start_pickup(self, actor: CurrentUser, orders: list[OrderView]) -> LabReply:
        need = [o for o in orders if o.status in _NEEDS_PICKUP]
        if not need:
            o = orders[0]
            return LabReply(
                templates.PICKUP_NOT_NEEDED.format(test=o.test_name, status_reply=self.svc.reply(o))
            )
        if len(need) > 1:
            listed = ", ".join(f"{i}. {o.test_name}" for i, o in enumerate(need, 1))
            return LabReply(
                templates.WHICH_ORDER.format(options=listed),
                {
                    "kind": PENDING_KIND,
                    "stage": "order",
                    "orders": [{"id": o.order_id, "test": o.test_name} for o in need],
                },
            )
        return self._offer_windows(actor, need[0].order_id, need[0].test_name)

    def _offer_windows(self, actor: CurrentUser, order_id: str, test: str) -> LabReply:
        try:
            windows = self.svc.pickup_windows(actor, order_id)
        except LabUnavailable:
            return LabReply(templates.LAB_DOWN)
        except LabRejected:
            return LabReply(templates.PICKUP_NOT_NEEDED.format(test=test, status_reply=""))
        listed = "\n".join(f"{i}. {self._local(w)}" for i, w in enumerate(windows, 1))
        return LabReply(
            templates.PICKUP_OPTIONS.format(test=test, windows=listed),
            {
                "kind": PENDING_KIND,
                "stage": "window",
                "order_id": order_id,
                "test": test,
                "windows": [w.isoformat() for w in windows],
            },
        )

    def continue_pickup(
        self, actor: CurrentUser | None, pending: dict[str, Any], text: str
    ) -> LabReply:
        """The next step of a pickup in progress. A stop or "no" ends it, without writing."""
        if actor is None or actor.role is not Role.PATIENT:  # pragma: no cover - guarded
            return LabReply(templates.SIGN_IN)
        if is_stop(text) or (pending.get("stage") != "confirm" and is_no(text)):
            return LabReply(templates.PICKUP_DECLINED)
        stage = pending.get("stage")
        if stage == "order":
            orders = list(pending.get("orders") or [])
            pick = _choice(text, len(orders))
            if pick is None:
                listed = ", ".join(f"{i}. {o['test']}" for i, o in enumerate(orders, 1))
                return LabReply(templates.WHICH_ORDER.format(options=listed), pending)
            o = orders[pick - 1]
            return self._offer_windows(actor, str(o["id"]), str(o["test"]))
        if stage == "window":
            windows = [datetime.fromisoformat(w) for w in pending.get("windows") or []]
            pick = _choice(text, len(windows))
            if pick is None:
                listed = "\n".join(f"{i}. {self._local(w)}" for i, w in enumerate(windows, 1))
                return LabReply(
                    templates.PICKUP_OPTIONS.format(test=pending["test"], windows=listed), pending
                )
            window = windows[pick - 1]
            return LabReply(
                templates.PICKUP_READBACK.format(test=pending["test"], window=self._local(window)),
                {**pending, "stage": "confirm", "window": window.isoformat()},
            )
        # stage == "confirm": only an explicit yes writes (code decides, never a model)
        window = datetime.fromisoformat(str(pending["window"]))
        if is_no(text):
            return LabReply(templates.PICKUP_DECLINED)
        if not is_explicit_yes(text):
            return LabReply(
                templates.PICKUP_READBACK.format(test=pending["test"], window=self._local(window)),
                pending,
            )
        try:
            self.svc.schedule_pickup(actor, str(pending["order_id"]), window)
        except LabUnavailable:
            return LabReply(templates.LAB_DOWN)
        except LabRejected:
            return self._offer_windows(actor, str(pending["order_id"]), str(pending["test"]))
        return LabReply(
            templates.PICKUP_DONE.format(test=pending["test"], window=self._local(window)),
            done=True,
        )
