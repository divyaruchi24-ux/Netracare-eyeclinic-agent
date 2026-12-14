"""A mock **partner lab** MCP server (Phase 6). It stands in for an external lab's system: its
own process, database (`lab_store.py`) and service token.

Tools and the scope each needs:

| tool | scope |
|---|---|
| `get_order_status(order_ref)` | `lab:orders:read` |
| `list_report_events(after_id, limit)` | `lab:orders:read` |
| `list_pickup_windows(order_ref, from_date)` | `lab:orders:read` |
| `schedule_sample_pickup(order_ref, window_start)` | `lab:pickup:write` |
| `get_report_values(order_ref)` | `lab:results:read` (**never granted to the clinic**) |

The clinic's token (`LAB_MCP_TOKEN`) carries `LAB_CLIENT_SCOPES` only, so even a bug on the
clinic side could not fetch result values. Order status payloads include the lab's free-text
`notes` (which may contain values or injected instructions), exactly as a real partner might;
the clinic must whitelist what it uses (`labs/service.py`).
"""

from __future__ import annotations

import hmac
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session, sessionmaker

from netracare.domain.clock import Clock
from netracare.mcp.auth import McpDenied
from netracare.mcp.lab_store import LabOrderRow, events_since, utc
from netracare.mcp.scopes import LAB_CLIENT_SCOPES, LAB_TOOL_SCOPES, LabScope

LAB_TZ = ZoneInfo("Asia/Kolkata")
OPEN, CLOSE = time(7, 0), time(19, 0)  # pickups Mon-Sat, 2-hour windows
WINDOW = timedelta(hours=2)


@dataclass(frozen=True)
class LabClient:
    client_id: str
    scopes: frozenset[str]


class StaticTokenVerifier:
    """The partner lab knows one client: the clinic, holding `LAB_MCP_TOKEN`."""

    def __init__(self, token: str) -> None:
        self._token = token

    async def verify_token(self, token: str) -> AccessToken | None:
        if not self._token or not hmac.compare_digest(token, self._token):
            return None
        return AccessToken(
            token=token,
            client_id="netracare-clinic",
            scopes=sorted(str(s) for s in LAB_CLIENT_SCOPES),
        )


class LabOut(BaseModel):
    ok: bool = True
    data: dict[str, Any] = Field(default_factory=dict)


def _order_view(row: LabOrderRow) -> dict[str, Any]:
    return {
        "order_ref": row.order_ref,
        "test_code": row.test_code,
        "test_name": row.test_name,
        "status": row.status,
        "ordered_at": utc(row.ordered_at).isoformat(),
        "ready_at": utc(row.ready_at).isoformat() if row.ready_at else None,
        "pickup_window_start": (
            utc(row.pickup_window_start).isoformat() if row.pickup_window_start else None
        ),
        "notes": row.notes,  # free text: untrusted for the clinic
    }


def pickup_windows(now: datetime, from_day: date, n: int = 3) -> list[datetime]:
    """The next `n` 2-hour pickup windows from `from_day` (lab-local), skipping Sundays and
    anything less than an hour away."""
    out: list[datetime] = []
    day = from_day
    while len(out) < n and day < from_day + timedelta(days=14):
        if day.weekday() != 6:
            t = datetime.combine(day, OPEN, LAB_TZ)
            while t + WINDOW <= datetime.combine(day, CLOSE, LAB_TZ) and len(out) < n:
                if t >= now + timedelta(hours=1):
                    out.append(t)
                t += WINDOW
        day += timedelta(days=1)
    return out


class LabServer:
    def __init__(
        self,
        factory: sessionmaker[Session],
        clock: Clock,
        *,
        token: str | None = None,
        bound: LabClient | None = None,
    ) -> None:
        self.factory = factory
        self.clock = clock
        self.bound = bound
        auth: dict[str, Any] = {}
        if token is not None:  # HTTP: bearer = LAB_MCP_TOKEN
            auth = {
                "token_verifier": StaticTokenVerifier(token),
                "auth": AuthSettings(
                    issuer_url="http://localhost:8601",
                    resource_server_url="http://localhost:8601/mcp",
                    validate_token_resource=False,
                ),
            }
        self.mcp = MCPServer("partner-lab-mock", instructions="Mock partner lab.", **auth)
        self._register()

    def _client(self) -> LabClient:
        if self.bound is not None:
            return self.bound
        from mcp.server.auth.middleware.auth_context import get_access_token

        tok = get_access_token()
        if tok is None:
            raise McpDenied("not_authenticated", "lab token required")
        return LabClient(tok.client_id, frozenset(tok.scopes))

    def _require(self, tool: str) -> None:
        if str(LAB_TOOL_SCOPES[tool]) not in self._client().scopes:
            raise McpDenied("forbidden_scope", f"this client may not call {tool}")

    @contextmanager
    def _order(
        self, order_ref: str, *, write: bool = False
    ) -> Iterator[tuple[Session, LabOrderRow]]:
        with self.factory() as s:
            row = s.get(LabOrderRow, order_ref)
            if row is None:
                raise McpDenied("order_not_found", f"no order {order_ref}")
            yield s, row
            if write:
                s.commit()

    def _register(self) -> None:
        m = self.mcp

        @m.tool(description="Status of one order (with the lab's free-text notes).")
        def get_order_status(order_ref: str) -> LabOut:
            self._require("get_order_status")
            with self._order(order_ref) as (_, row):
                return LabOut(data=_order_view(row))

        @m.tool(description="Order events after `after_id` (status changes, report ready).")
        def list_report_events(after_id: int = 0, limit: int = 100) -> LabOut:
            self._require("list_report_events")
            rows = events_since(self.factory, after_id, max(1, min(limit, 500)))
            events = [
                {"event_id": r.id, "order_ref": r.order_ref, "kind": r.kind, "status": r.status,
                 "at": utc(r.at).isoformat()}
                for r in rows
            ]  # fmt: skip
            return LabOut(data={"events": events})

        @m.tool(description="Next 3 sample-pickup windows (Mon-Sat 07:00-19:00, 2 hours).")
        def list_pickup_windows(order_ref: str, from_date: date | None = None) -> LabOut:
            self._require("list_pickup_windows")
            now = self.clock.now_utc()
            with self._order(order_ref) as (_, row):
                if row.status not in ("ordered", "sample_scheduled"):
                    raise McpDenied("pickup_not_needed", f"order is {row.status}")
            start = from_date or now.astimezone(LAB_TZ).date()
            windows = [w.isoformat() for w in pickup_windows(now, start)]
            return LabOut(data={"windows": windows, "window_hours": 2})

        @m.tool(description="Book a sample pickup at the start of one of the offered windows.")
        def schedule_sample_pickup(order_ref: str, window_start: datetime) -> LabOut:
            self._require("schedule_sample_pickup")
            now = self.clock.now_utc()
            ws = window_start if window_start.tzinfo else window_start.replace(tzinfo=LAB_TZ)
            local = ws.astimezone(LAB_TZ)
            if ws < now + timedelta(hours=1):
                raise McpDenied("window_in_past", "that pickup time has passed")
            valid = pickup_windows(now, local.date(), n=6)
            if local.weekday() == 6 or local not in valid:
                raise McpDenied("window_unavailable", "pick one of the offered windows")
            with self._order(order_ref, write=True) as (s, row):
                if row.status not in ("ordered", "sample_scheduled"):
                    raise McpDenied("pickup_not_needed", f"order is {row.status}")
                same = row.pickup_window_start and utc(row.pickup_window_start) == ws.astimezone(
                    UTC
                )
                if not same:  # idempotent: the same window again changes nothing
                    from netracare.mcp.lab_store import LabEventRow

                    row.status = "sample_scheduled"
                    row.pickup_window_start = ws.astimezone(UTC)
                    s.add(LabEventRow(order_ref=order_ref, kind="status_changed",
                                      status="sample_scheduled", at=now))  # fmt: skip
                return LabOut(data=_order_view(row))

        @m.tool(description="Result values (clinicians' systems only).")
        def get_report_values(order_ref: str) -> LabOut:
            self._require("get_report_values")
            with self._order(order_ref) as (_, row):
                return LabOut(data={"order_ref": row.order_ref, "values": dict(row.values)})


def build_lab_server(
    factory: sessionmaker[Session],
    clock: Clock,
    *,
    token: str | None = None,
    bound: LabClient | None = None,
) -> MCPServer:
    return LabServer(factory, clock, token=token, bound=bound).mcp


CLINIC_CLIENT = LabClient("netracare-clinic", frozenset(str(s) for s in LAB_CLIENT_SCOPES))
RESULTS_CLIENT = LabClient("lab-clinician-portal", frozenset(str(s) for s in LabScope))
