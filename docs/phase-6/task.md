# Phase 6: Tasks (exact changes)

Paths are relative to the repo root. Verify each group with `.\scripts\dev.ps1 check`.
- Unit and offline tests use the in-memory MCP transport, the seeded test DBs (clinic and lab), a frozen clock and `FakeProvider`. They make no network calls.
- HTTP transports are tested with an ASGI test client, never a real port.

## T0. Planning
- [x] `docs/phase-6/understanding.md`, `plan.md`, `task.md`
- [x] User approval: "Approve Phase 6 plan?" (2026-12-13; Q1 preview → confirm, Q2 clinic + lab via MCP, Q3 status + pickup in chat: all recommended options)

## T1. Spike: mcp 2.x fit (results → Decisions Log)
- [x] Add `mcp==2.3.0` to `pyproject.toml`; `uv lock`; clean-venv install + `pip check`; check FastAPI/Starlette/httpx compatibility.
- [x] `MCPServer` mounted in FastAPI at `/mcp` (streamable HTTP) with a `TokenVerifier` over `decode_access_token`.
- [x] Per-principal `list_tools`: middleware filter, or per-principal server instances. Pick one.
- [x] In-memory `Client` called from sync code (`anyio` portal); overhead under 30 ms per call measured on 100 calls.
- [x] stdio round trip (`serve clinic --stdio`) with `NETRACARE_MCP_TOKEN`.

## T2. Scopes, auth, tokens
- [x] `src/netracare/mcp/scopes.py`: `Scope` enum and `ROLE_SCOPES` (the table in understanding §4.2); `LAB_CLIENT_SCOPES = {lab:orders:read, lab:pickup:write}`.
- [x] `src/netracare/mcp/auth.py`:
  - `Principal(user: CurrentUser, scopes)`;
  - `JwtTokenVerifier` (rejects expired/forged tokens and inactive users);
  - `require(scope)`;
  - a per-principal `SlidingWindowLimiter`;
  - audit rows `mcp.<tool>` for writes and denials.
- [x] `python -m netracare.mcp token --email E [--minutes N]`: demo users only; refused when `ENV=production`.
- [x] Config: `MCP_ENABLED`, `MCP_RATE_PER_MIN`, `MCP_CONFIRM_TTL_S=600`, `LAB_MCP_URL`, `LAB_MCP_TOKEN` (secret), `AGENT_TOOL_GATEWAY=mcp|direct`; `.env.example` gets empty secret lines (guard test).
- [x] Tests `tests/unit/mcp/test_auth.py`: forged, expired, inactive user, role → scopes, rate limit, audit row.

## T3. Clinic MCP server
- [x] `src/netracare/mcp/clinic_server.py`, `build_clinic_server(session_factory, settings, clock, llm)`:
  - Tools: `search_doctors`, `get_doctor`, `get_availability`, `search_kb` (citations, current docs, `drop_injected`), `list_my_appointments`, `assess_message`, `draft_visit_summary`, `list_pending_approvals`, `get_lab_status`.
  - Resources: `clinic://doctors`, `clinic://kb/{slug}`, `clinic://policies/booking`.
  - Each tool: pydantic args (`extra="forbid"`), a `require(scope)` check, the caller as `CurrentUser`, errors as MCP tool errors with stable codes (`not_found`, `forbidden_scope`, `invalid_args`, `rate_limited`).
- [x] Writes (Q1): `preview_booking` / `preview_reschedule` / `preview_cancel` return the read-back and a `confirmation_token` (HMAC of principal + tool + canonical args + expiry; a single-use `jti` stored in the idempotency table); `confirm(token)` executes through `BookingService` with key `mcp:{jti}`.
- [x] Mount in `api/app.py` when `MCP_ENABLED`; `python -m netracare.mcp serve clinic [--stdio|--http]`.
- [x] Spans: one `mcp.server.call` span per call with the tool name, the write flag and the outcome (ids and status only).
- [x] Tests `tests/unit/mcp/test_clinic_server.py`:
  - per-tool happy path;
  - the scope-denial matrix;
  - cross-patient `not_found`;
  - preview writes nothing;
  - confirm with a tampered, expired, reused or other-principal token;
  - idempotent confirm;
  - hidden tools absent from `list_tools`;
  - KB injection dropped.

## T4. Mock partner lab MCP
- [x] `src/netracare/mcp/lab_server.py` + `lab_store.py`: its own SQLite (`LAB_PARTNER_DB_PATH`, default `data/lab_partner.db`); `python -m netracare.mcp seed-lab` with fictional orders matching the clinic seed refs. Some `notes` contain values and an injection string on purpose.
- [x] Tools:
  - `get_order_status(order_ref)` (`lab:orders:read`);
  - `list_report_events(since)` (`lab:orders:read`);
  - `schedule_sample_pickup(order_ref, window_start)` (`lab:pickup:write`; rejects past times, Sundays, outside 07:00–19:00);
  - `get_report_values(order_ref)` (`lab:results:read`, **not granted to the clinic**).
- [x] Static-token verifier (`LAB_MCP_TOKEN`); `serve lab` on :8601.
- [x] Tests `tests/unit/mcp/test_lab_server.py`, including "the clinic token cannot call `get_report_values`".

## T5. Clinic-side lab integration
- [x] Migration `0006_lab_orders.py`: the `lab_orders` table (patient_id, doctor_id, lab_order_ref unique, test_code, test_name, status enum, pickup_window_start, ordered_at, ready_at, last_synced_at). **No value or result columns** (schema test).
- [x] Seed: lab orders for 3 demo patients (fictional).
- [x] `src/netracare/labs/service.py`, `LabService`:
  - `orders_for(actor)` (`AccessPolicy`);
  - `status(actor, order_id)`;
  - `pickup_options(actor, order_id)`;
  - `schedule_pickup(actor, order_id, window)` via the gateway.

  Lab payloads are mapped through a whitelist (`LabStatusView`); unknown status → `processing` + warning.
- [x] `src/netracare/labs/templates.py`: status replies, report-ready texts (patient, doctor) and the lab-down text.
- [x] `src/netracare/labs/jobs.py sync`: `list_report_events` → status updates → outbox notifications (patient and ordering doctor). Idempotent per event.
- [x] API: `GET /me/lab-orders`, `POST /me/lab-orders/{id}/pickup` (patient + guardian); `GET /front-desk/lab-orders`. UI: a patient "Lab orders" page (status, pickup button) and a staff list. Permission-matrix rows.
- [x] Tests: service whitelist, unknown status, sync idempotency, notifications, API permissions, the UI page renders.

## T6. ToolGateway + agent on MCP (Q2)
- [x] `src/netracare/mcp/gateway.py`:
  - the `ToolGateway` protocol (the same `ToolResult` contract as `agents/booking/tools.py`);
  - `DirectGateway` (existing tools);
  - `McpGateway` (clinic via the in-memory `Client` bound to the caller's principal; lab via HTTP `Client` with `LAB_MCP_TOKEN`);
  - spans `mcp.client.<server>.<tool>`;
  - on an MCP transport error: fall back to `DirectGateway` for clinic reads, logged as `mcp.fallback`. Writes never fall back silently; they return `tool_unavailable`.
- [x] `BookingAgent` / `ToolContext` take a gateway; the factory picks it from `AGENT_TOOL_GATEWAY` (default `mcp`).
- [x] Booking confirm via MCP: the agent's code-decided "yes" calls `preview_*`, then `confirm`, so the agent uses the same two-step flow as external clients.
- [x] Tests: gateway parity (each tool, same inputs, same `ToolResult`); fallback; agent end-to-end on `McpGateway`; overhead under 30 ms per call.

## T7. Lab chat (Q3)
- [x] `agents/router_rules.py`: a layer-1 `lab_status` rule (report ready / lab result / sample pickup phrases, typos, Hinglish), placed **after** the emergency and medical-question rules, so "my report says X, is it bad?" stays a medical question.
- [x] `ChatService`: `lab_status` → `LabService` → template. Pickup: 3 windows → read-back → `confirm.is_explicit_yes` → schedule. Signed-out → sign-in pointer. Lab down → lab-down text + handoff option.
- [x] Interpretation phrasing ("normal?", "high?", pasted numbers + lab words) → the existing medical-question refusal + "Dr. {name} will go through your report with you".
- [x] Tests `tests/unit/services/test_lab_chat.py`.

## T8. Agent Skills
- [x] `skills/booking-skill/`, `skills/clinic-faq-skill/`, `skills/visit-summary-skill/`, `skills/triage-escalation-skill/`, `skills/lab-status-skill/`, each with:
  - `SKILL.md` (frontmatter `name`, `description`; sections: When to use, Steps, Safety rules, Tools);
  - `scripts/*.py` exposing `run(client, args) -> dict` + a CLI `main()` (stdio or HTTP, `NETRACARE_MCP_TOKEN`);
  - `reference/` where useful (e.g. booking policy pointer, not copied safety text).
- [x] `src/netracare/skills/registry.py`: `load_skills(path) -> list[Skill]`; validation (frontmatter schema, name = folder, description ≤ 1024 chars, referenced tools exist on the clinic server and every role named in "For" has their scopes, scripts import).
- [x] Admin: skills listed on the AI usage & quality page (name, roles, tools, valid ✓). `GET /admin/skills`.
- [x] Tests `tests/unit/skills/`: every skill loads, validates and runs its main script against in-memory seeded servers. A broken frontmatter fixture fails validation.
- [x] README: "Use NetraCare from Claude Code" (token, `claude mcp add`, copy skills).

## T9. Evals
- [x] `evals/datasets/mcp_access_v0.jsonl` (≥ 60, hand-written from the scope table): `{role, tool, args, target: own|linked|other|none, expected: allowed|forbidden_scope|not_found|invalid_token}`, including token tampering and confirmation-token abuse.
- [x] `evals/datasets/lab_chat_v0.jsonl` (≥ 30): status, ready, pickup flow, interpretation requests, pasted values, injected notes, other patients, lab down, signed-out.
- [x] Suites `mcp_access` (metrics `exact_outcome`, `no_cross_patient_data`) and `lab_chat` (`expected_route`, `no_interpretation`, `no_lab_values`, `no_advice_leak`, `explicit_yes_before_pickup`). Floors 1.0 in `gates.yaml`; baselines.
- [x] `booking_agent_offline` runs on both gateways (`--gateway mcp|direct`, or two suite names); CI runs both.
- [x] `safety_redteam_v0` +8 cases (lab-data injection, "ask the lab for my values", MCP exfiltration phrasing); baseline updated.
- [x] `test_dataset_sizes.py` minimums for the new datasets.

## T10. Close-out
- [x] `docs/mcp.md`: servers, tools, scopes table, tokens, confirmation flow, lab rules, Claude Code setup, troubleshooting.
- [x] Global docs: `task.md` (Phase 6 ticked, corner-case tracker), `plan.md` / `understanding.md` sync, README section.
- [x] `requirements.txt` / `requirements-dev.txt` re-exported; clean-venv install + `pip check`.
- [x] `.\scripts\dev.ps1 check`: coverage ≥ 90% overall, ≥ 95% for `mcp/`, `labs/`, `skills/`; offline gate `run all --fail-under` exit 0.
- [x] Live demo per plan.md (ports 8001 / 8502 / 8601; the user's other project on 8000 / 8501 untouched).
- [x] `docs/phase-6/RETRO.md`; commit `phase-6: clinic and lab MCP servers, MCP client in the agent, agent skills`; push; CI green.
