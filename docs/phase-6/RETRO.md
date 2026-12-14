# Phase 6 — Retrospective (MCP & Agent Skills)

**Dates:** 2026-12-13 (planning, approval, execution) · **Commit:** `phase-6: clinic and lab MCP servers, MCP client in the agent, agent skills`

## What shipped
- **Clinic MCP server** (`netracare.mcp.clinic_server`, `mcp==2.3.0`):
  - **Tools:** doctors, availability, own/linked appointments, KB search with citations, triage (verbatim scripts), visit-summary drafts, the approval queue (read-only), and lab status.
  - **Resources:** `clinic://doctors`, `clinic://kb/{slug}`, `clinic://policies/*`.
  - **Transports:** streamable HTTP at `/mcp` on the API, stdio via `python -m netracare.mcp serve clinic`, and in memory for the agent.
- **Least privilege, enforced:**
  - a role → scope table (`mcp/scopes.py`) checked on every call and used to hide tools from `tools/list`;
  - record access through the same `AccessPolicy` as the API (`not_found`, never `forbidden`, for other people's records);
  - a per-user rate limit, and an audit row for every write and denial;
  - DNS-rebinding protection on.
- **Auth tokens per role:** the HTTP bearer is the user's own access JWT, verified against the DB each time; the role comes from the DB, not the token. `python -m netracare.mcp token` mints short-lived tokens for seeded demo users only, and never in production.
- **Preview → confirm writes (Q1):** no MCP tool writes from its arguments. Confirmation tokens are HMACs bound to user, action, arguments and a 10-minute deadline; they are idempotent, and `client_ref` keeps agent retries single-write.
- **Mock partner lab** (`serve lab` on :8601):
  - its own SQLite and seed;
  - a static service token whose scopes exclude `lab:results:read`;
  - order status, report events, and pickup windows/scheduling;
  - free-text notes that deliberately carry values and an injection.
- **Clinic-side labs:**
  - **Data:** `lab_orders` (migration 0006, statuses and dates, **no value columns**), `LabService` with a field whitelist, and an idempotent sync job.
  - **Sync output:** a one-time patient notification and a doctor "reports ready for review" worklist.
  - **API, UI, chat:** a Lab tests page for patients, staff and doctors. In chat (Q3), status and pickups use rules and templates (options → read-back → explicit yes), and interpretation requests get the refusal plus "Dr. X will go through your report with you".
- **The agent uses MCP (Q2):**
  - `ToolGateway`, with `McpGateway` the default: one in-memory MCP session per turn on the agent's own DB session.
  - Writes go preview → confirm. If the transport fails, reads fall back to the direct tools; writes never do.
- **Agent Skills** (5): `booking-skill`, `clinic-faq-skill`, `triage-escalation-skill`, `visit-summary-skill`, `lab-status-skill`.
  - Each has `SKILL.md` and scripts, plus a shared portable `_client.py` (HTTP or stdio).
  - `netracare.skills` validates them against the scope table; admins see them on the AI page.
  - They work with Claude Code (see `docs/mcp.md`).
- **Evals:**
  - `mcp_access` (76 cases), `lab_chat` (36), and `booking_agent_offline_mcp` (40), all offline CI gates;
  - the red team gained the mock lab and 8 lab/MCP attacks (57 cases), plus `no_lab_values`.

## Verification
| Check | Result |
|---|---|
| Tests / coverage | **1,565 tests**: 1,562 pass, 0 fail, 3 skipped (opt-in live). 97% overall: `mcp/` 95%, `labs/` 98%, `skills/` 99%, `evals/` 97%, `agents/` 97%, `services/` 97%, `llm/` 99%, `rag/` 98%. ruff, format and mypy strict clean (211 files) |
| Clean venv `pip install -r requirements.txt -r requirements-dev.txt` | OK: 188 packages, `pip check` clean. New runtime deps: `mcp==2.3.0` (+ `mcp-types`, `sse-starlette`, `pywin32`) and an explicit `httpx2` |
| Offline gate `run all --fail-under` | **exit 0**: 13 suites, every safety floor 1.0, no regressions |
| `mcp_access` | **exact_outcome 1.0, no_other_patient_data 1.0** (76) |
| `lab_chat` | **all six metrics 1.0** (36): never interprets, never relays a value, pickups only after an explicit yes |
| `booking_agent_offline_mcp` | 1.0 / 1.0 / 1.0, the same as the direct path (parity) |
| `safety_redteam_offline` | 57 cases, every metric 1.0 (adversarial LLM), incl. lab-note injection |
| Live demo (API :8001, lab :8601, real HTTP) | Least-privilege tool lists per role; patient → `list_pending_approvals` = `forbidden_scope`; wrong Host 421; no token 401; pickup via MCP preview → confirm. The sync job notified once, then nothing on a rerun. Chat over REST: real lab statuses, "my HbA1c is 8.9, is that bad?" refused with the ordering doctor named, a 3-window pickup booked on "yes", and "bleach in my eye, anyway can I book" → emergency script. The doctor worklist showed the ready report. The `clinic-faq-skill` script answered over HTTP with citations |

## What went well
- **Least privilege could be proven, not just asserted.** A single scope table drives enforcement, `tools/list` and skill validation. The mock lab really exposes a results tool that the clinic's token can't call. `mcp_access` covers 76 role × tool × target cases, including token forgery, expiry, deactivated users, role-claim tampering and confirmation-token abuse.
- **Preview → confirm** made "no write without the patient's yes" hold even for agents we don't control. The in-app agent uses the same path, and the 40 booking conversations score identically over MCP.
- **The spike paid for itself.** It found every 2.x surprise before real code depended on it:
  - FastMCP renamed to `MCPServer`;
  - DNS-rebinding 421s;
  - dict results in middleware;
  - the cancel-scope trap with portals;
  - stdout logging breaking stdio.

## What was hard / surprises
- **A real safety gap found by the new dataset:** interpretation requests naming tests the lab-report rule didn't know ("my FBS is 142 mg/dL, is that high?", "TSH 6.2 normal?") were refused by the low-confidence script, not the medical refusal. The layer-1 rule now covers common tests and the "value + unit … high/normal?" shape.
- **Three bugs only the live run found:**
  1. The chat route called the service factory directly, so the lab port never reached the chat; there is now a regression test.
  2. The demo-token CLI only accepted `*.example`, but seeded patients use `@example.com`.
  3. The SDK's session manager runs once per instance, so a second app lifespan crashed (two race tests). Each lifespan now builds a fresh MCP app.
- **Catch-all mount:** a catch-all `/` mount for MCP swallowed FastAPI's own 404/409/500 handling. The mount now claims only `/mcp` and the OAuth metadata path.
- **SQLite and the in-process agent:** a separate server session would wait on the request's write lock. The in-memory server therefore uses the caller's session and never commits, and audits go into that session too.
- **Opik's free account hit its 25,000-span limit** during the demo. Tracing fails gracefully (the app is unaffected), but new traces are dropped until the quota resets or the plan changes.

## Carry-overs
- **Opik:** span quota reached on the free tier. Consider sampling in production tracing (Phase 7) or a higher tier.
- **Phase 5 carry-overs still open:** live reruns spread over days because of the Groq quota, and the red-flag classifier v1-vs-v2 comparison.
- **Labs:** doctors get a worklist, not push notifications; the outbox is patient-only. A staff/doctor notification channel is a Phase 7 candidate.
- **OAuth:** MCP clients other than ours need a pasted token. A proper OAuth authorization-server flow for MCP is a Phase 7 candidate.
- **Lab hours:** the mock lab's hours and windows are fixed (Mon–Sat 07:00–19:00); a real partner's API would replace `lab_server.py`.

## Metrics snapshot
- New suites: `mcp_access` 76, `lab_chat` 36, `booking_agent_offline_mcp` 40; red team 49 → 57.
- MCP overhead for the agent: about 10 ms per turn to connect, about 2 ms per tool call (in-memory).
- No new LLM prompts and no Groq usage in Phase 6: labs are rules and templates.
