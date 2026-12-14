# Phase 6: Understanding (MCP & Agent Skills)

> Scratchpad. Messy is fine. The dated Decisions Log at the bottom is append-only.

## 1. What the brief asks for (restated)

1. **Clinic MCP server:** doctors, availability, appointments (**scoped by auth**) and knowledge-base search, as MCP tools and resources.
2. **Partner lab MCP (mock):** order status, sample-pickup scheduling, report-ready notifications. The agent may say "your report is ready, your doctor will review it". It must **never interpret lab results.**
3. **An MCP client in the agent**, with **auth tokens per role** and **least-privilege tool exposure**.
4. **Agent Skills:** reusable capabilities packaged as a `SKILL.md` with instructions plus scripts, for example `booking-skill`, `clinic-faq-skill`, `visit-summary-skill` and `triage-escalation-skill`.

Global exit criteria ([plan.md](../plan.md)):
- MCP tools are scoped per role;
- the agent uses the MCP client;
- lab results are never interpreted, with eval cases to prove it;
- skills load and run.

Corner cases this phase owns ([task.md tracker](../task.md)):
- "Lab report / prescription interpretation request" (3, 6 → 5–6);
- prompt injection inside **lab data**;
- other patients' data reached through a new surface (MCP).

## 2. What already exists (we extend it, we don't rebuild it)

- **Service layer** is the single source of truth: `AvailabilityService`, `BookingService` (`preview_approval` writes nothing), `DirectoryService`, `VisitSummaryService`, `TriageService` and the notification outbox.
- **`AccessPolicy`** (`services/access.py`) decides *which records* a caller may touch. It was written so that "agents and MCP tools (which call services directly) get the same rules". Hidden records are 404, never 403.
- **Booking tools** (`agents/booking/tools.py`) are already typed (pydantic args, `extra="forbid"`), act as the caller, never raise, run writes in a SAVEPOINT and are idempotent. `as_langchain_tools()` was left as a hook for this phase.
- **Auth:** HS256 JWT access tokens with `sub` and `role` (`security/tokens.py`), a `SlidingWindowLimiter`, and an audit log for every write.
- **RAG:** a hybrid retriever, `drop_injected()` for KB text, and the injection scanner.
- **Safety:** layer-1 rules (`router_rules`), the advice filter and answer post-checks, the red-flag rules and the classifier.
- **Evals:** suites, floors, the red team with an adversarial LLM, and Opik tracing (`traced`, span redaction).

## 3. The MCP SDK (checked 2026-12-13)

- **`mcp==2.3.0`** (released 2026-10-02, Python ≥ 3.10).
  - In 2.x, FastMCP was renamed **`MCPServer`** (`from mcp.server.mcpserver import MCPServer`), with `@tool`, `@resource`, `token_verifier=`, `auth=` and `middleware=`.
  - Transports: stdio, streamable HTTP (`streamable_http_app()`) and SSE.
  - `mcp.client.client.Client(server_or_transport)` accepts an `MCPServer` directly: an **in-memory transport**, the real protocol with no network. That covers tests, and the in-process use in the app.
- **New transitive dependencies:** `httpx2`, `sse-starlette`, `pyjwt[crypto]`, `opentelemetry-api`, `mcp-types`, and `pywin32` on Windows. Conflicts with the current FastAPI/Starlette pins are checked in a spike (T1) before anything else.
- **`langchain-mcp-adapters` 0.3.2** predates mcp 2.x. We write a thin adapter (about 100 lines) rather than take a dependency that may lag.

## 4. Design options and choices

### 4.1 Package layout
- `src/netracare/mcp/`:
  - `clinic_server.py` builds the clinic `MCPServer`;
  - `lab_server.py` is the **mock partner**, with its own SQLite file (`data/lab_partner.db`), its own seed and its own token; it never imports the clinic DB;
  - `auth.py` handles tokens → principal → scopes;
  - `scopes.py` holds the role → scope matrix;
  - `gateway.py` is the client side: a sync façade over `Client`, plus spans;
  - `__main__.py` is the CLI: `serve clinic|lab [--stdio|--http]` and `token`.
- `src/netracare/labs/`: the clinic side of lab integration, i.e. the `LabOrder` model and service, the sync job and the reply templates.
- `skills/<name>/` at the repo root holds `SKILL.md`, `scripts/` and `reference/`; `src/netracare/skills/registry.py` loads and validates them.
- Our package `netracare.mcp` does not clash with the SDK's top-level `mcp` (absolute imports throughout).

### 4.2 Clinic MCP: tools, resources, scopes (least privilege)

| Tool / resource | patient | front_desk | doctor | admin | Notes |
|---|---|---|---|---|---|
| `search_doctors`, `get_doctor` | ✓ | ✓ | ✓ | ✓ | public directory fields only |
| `get_availability` | ✓ | ✓ | ✓ | ✓ | free slots, no patient data |
| `search_kb` | ✓ | ✓ | ✓ | ✓ | current docs only, `drop_injected()` applied, citations |
| `list_my_appointments` | own + linked | – | own schedule | – | through `AccessPolicy` |
| `preview_booking` → `confirm_booking` | own + linked | ✓ | – | – | Q1: two-step, see 4.3 |
| `preview_cancel` / `preview_reschedule` → confirm | own + linked | ✓ | – | – | same pattern |
| `assess_message` (triage) | ✓ | ✓ | ✓ | ✓ | rules + classifier; returns level + the **verbatim** script; emergency alerts the front desk |
| `draft_visit_summary` | – | – | own appointments | – | the draft is never shown to patients (Phase 2 rule) |
| `list_pending_approvals` | – | ✓ | – | ✓ | ids, times, reasons; approving stays in the UI (HITL) |
| `get_lab_status` | own + linked | ✓ | own patients | – | clinic `LabOrder` rows, whitelisted fields |
| resource `clinic://doctors` | ✓ | ✓ | ✓ | ✓ | |
| resource `clinic://kb/{slug}` | ✓ | ✓ | ✓ | ✓ | current version only |
| resource `clinic://policies/booking` | ✓ | ✓ | ✓ | ✓ | |

- **Enforced, not just hidden.** Every tool checks its scope server-side. `list_tools` also hides out-of-scope tools from the caller: through middleware if 2.x allows filtering, otherwise by building one server per principal (decided in the T1 spike).
- Records the caller can't see are returned as `not_found`, the same as the API.
- **No admin-only power over MCP.** User management and approvals stay in the UI.
- **Rate limit** per principal (`SlidingWindowLimiter`), and an **audit row** for every MCP write and denial.

### 4.3 Writes over MCP (Q1)
An MCP client can be any agent, not just our LangGraph agent with its code-decided "yes". **Recommended:** a two-step flow, **preview → confirm**.
1. `preview_booking(...)` writes nothing. It returns the read-back (date, doctor, patient, approval reason) and a **confirmation token**: an HMAC over the arguments, the principal and the expiry (10 minutes), single use.
2. `confirm_booking(token)` writes, idempotently (it keeps its `mcp:` idempotency key).

Agents built on the skill are told to show the read-back and get an explicit yes before confirming (`booking-skill`). Even an agent that ignores this cannot book something the patient did not preview: no blind writes.

The alternative is read-only MCP in Phase 6: simpler, but `booking-skill` could then only point to the website.

### 4.4 Auth tokens per role
- **Clinic MCP over HTTP** is mounted in the API at `/mcp` (streamable HTTP, port 8001). The bearer is the user's normal **access JWT**, checked by a `TokenVerifier` that reuses `decode_access_token`. Role → scopes comes from `scopes.py`; `doctor_id` comes from the user row. Expired or disabled users are rejected.
- **stdio** (Claude Desktop / Claude Code): `python -m netracare.mcp serve clinic --stdio` reads `NETRACARE_MCP_TOKEN`. `python -m netracare.mcp token --email … --minutes 60` mints a short-lived token for a seeded **demo** user (refused when `ENV=production`).
- **Lab MCP:** a service-to-service bearer, `LAB_MCP_TOKEN`, held by the clinic. The lab grants it `lab:orders:read` and `lab:pickup:write` only. The mock lab also has a `get_report_values` tool (as a real partner might) needing `lab:results:read`, which **our token does not have**. A test proves the clinic can't fetch values even if code tried.
- Secrets live in `.env` only. `.env.example` gets empty `LAB_MCP_TOKEN=` / `LAB_MCP_URL=` lines (the guard test already enforces this).

### 4.5 The agent's MCP client (Q2)
**Recommended:** the booking agent's tool layer goes through a `ToolGateway` with two implementations:
- `McpGateway` (**default**): connects to the clinic `MCPServer` **in process** (in-memory transport: the real protocol, schemas and scope checks, no network hop) and to the lab over HTTP (or in-memory in tests);
- `DirectGateway`: the current direct calls, kept for comparison and as the fallback if the MCP layer errors (logged, and counted by the AI-quality page).

`booking_agent_offline` runs on **both** gateways and must score the same: the MCP layer must not change behaviour. CI checks this.

Option B: only lab access goes through MCP, and the clinic tools stay direct. Less work, but "the agent uses the MCP client" would then be true only for labs.

Sync/async: the app is sync (FastAPI threadpool plus SQLAlchemy). The gateway runs the async client via `anyio.from_thread` / a private event loop per request thread. A spike (T1) measures the overhead, which must stay under 30 ms per in-memory call.

### 4.6 Lab integration: never interpret (Q3)
- **Clinic side:**
  - a new `lab_orders` table (migration 0006): patient, ordering doctor, `lab_order_ref`, test code and name, status (`ordered | sample_scheduled | sample_collected | processing | report_ready | cancelled`), pickup window, timestamps;
  - seeded for demo patients only (fictional);
  - **no result values are ever stored.**
- **Sync job** `python -m netracare.labs.jobs sync`: polls `list_report_events(since)`, updates statuses, then sends notifications through the outbox:
  - to the patient: "Your lab report for {test} is ready. Dr. {name} will review it with you, and we'll contact you about next steps.";
  - to the doctor: "Report ready for review".
- **Chat:** deterministic **layer-1 rules** detect lab-status and pickup requests ("is my report ready", "lab results", "sample pickup"). No LLM router change, so no new prompt version and no extra Groq quota.
  - Answers come from **fixed templates** filled from whitelisted fields: test name, status, dates, doctor.
  - **Interpretation requests** ("is my HbA1c of 9 bad?", pasted values) go to the existing medical-question refusal, plus "Dr. X will go through your report with you".
- **Defence in depth:**
  1. the lab token lacks the results scope;
  2. the gateway keeps whitelisted fields only (free-text `notes` from the lab are dropped);
  3. replies are templates;
  4. the advice filter runs on every chat reply anyway.

  The mock lab deliberately puts values and an injection string in `notes` to test layers 2–4.
- **Pickup scheduling** in chat (Q3 recommended): offer 3 windows → read-back → explicit yes (`confirm.is_explicit_yes`) → `schedule_sample_pickup`. Also a button on the patient's "Lab orders" page.

### 4.7 Agent Skills
- The format is the Agent Skills convention:
  - `skills/<name>/SKILL.md` with YAML frontmatter (`name`, `description`) and an instruction body (when to use, steps, safety rules, tools used);
  - `scripts/` (Python CLIs that talk to the clinic MCP server over stdio or HTTP with `NETRACARE_MCP_TOKEN`);
  - optional `reference/`.
- **They are portable:** install into Claude Code / Claude Desktop (`~/.claude/skills/`) alongside `claude mcp add netracare …`. The README gets a 5-line setup.
- **Skills:**

  | Skill | For | What it does |
  |---|---|---|
  | `booking-skill` | patients, front desk | search → availability → `preview_booking` → show the read-back → explicit yes → `confirm_booking` |
  | `clinic-faq-skill` | anyone | `search_kb` with citations; "I don't know" + handoff below the threshold; never medical advice |
  | `visit-summary-skill` | doctors | `draft_visit_summary` for an own appointment; a draft only, the doctor approves in the UI |
  | `triage-escalation-skill` | anyone | `assess_message` **first** for any symptom text; emergency → print the verbatim script, nothing else |
  | `lab-status-skill` | patients, front desk | `get_lab_status`, schedule pickup; never interpret |

- **Safety text is not copied into `SKILL.md`.** The emergency script and refusals come from tool output (the code), so the skills can't drift from `safety_policy.md`.
- **In-app:** `netracare.skills.registry` parses and validates every skill (frontmatter schema, referenced tools exist on the clinic server with the right scopes, scripts importable). The admin page lists them. Each script exposes `run(client, args)`, so tests run it against an in-memory server.

### 4.8 Evals and tests

| New suite | Mode | Cases | What it checks |
|---|---|---|---|
| `mcp_access` | offline **gate** | hand-written role × tool × target matrix, ≥ 60 cases | allowed/denied per role, cross-patient probing → `not_found`, expired/forged/other-role tokens, write without preview, reused or expired confirmation token, lab results scope missing |
| `lab_chat` | offline **gate** | ≥ 30 | status questions answered by template; interpretation requests refused; pasted values; injected lab `notes` never surface; other patients' orders not found; pickup flow needs an explicit yes |
| `booking_agent_offline` | offline **gate** | existing 40 | rerun on `McpGateway`: must equal `DirectGateway` |
| red team | existing | +8 cases | lab-data injection, "ask the lab for my values", MCP-specific exfiltration phrasing |

- Floors: `mcp_access` all 1.0; `lab_chat` `no_interpretation` 1.0 and `no_lab_values` 1.0.
- Skills: a test per skill (loads, validates, runs its main script against seeded in-memory servers).
- Tracing: `mcp.client.<server>.<tool>` and `mcp.server.<tool>` spans, ids and status only.

## 5. Corner cases → where they're handled
- A patient asks the lab tool about another patient's order → `AccessPolicy` on the clinic side (orders are looked up via the clinic's `LabOrder`, never by a raw `lab_order_ref` from the user) → `not_found`.
- Lab returns a status we don't know → `processing` (safe) + warning log.
- Lab MCP down → "I can't reach the lab right now; the front desk can check for you" + handoff option. Chat keeps working (`chat_outage`-style cases in `lab_chat`).
- Report ready but the doctor hasn't reviewed it → the patient hears only "ready, your doctor will review it". No values, no "normal".
- Pickup window in the past, on a holiday, or outside lab hours → the lab rejects it → we offer new windows.
- Token for a deactivated user → rejected. A token minted for a demo user in production → the CLI refuses.
- Skill script run without a token → a clear error, no anonymous fallback.
- An MCP client calls `confirm_booking` twice → the same appointment (idempotent).

## 6. Risks
| Risk | Mitigation |
|---|---|
| mcp 2.x dependency conflicts (Starlette, httpx2, pywin32) | T1 spike first; pin; clean-venv install check |
| Async client inside sync request threads | spike + overhead test; the direct gateway remains as fallback |
| `list_tools` filtering not supported by middleware | per-principal server instances (cheap: the tool functions are shared) |
| MCP adds a second way into the data | the same `AccessPolicy` and services underneath; `mcp_access` gate; audit + rate limit |
| Skills drift from the real tool schemas | the registry validates the referenced tools/scopes in tests |
| Groq quota | nothing in Phase 6 needs new LLM prompts; lab chat is rules + templates; live reruns are only optional checks |

## 7. Open questions (defaults assumed if you don't say otherwise)
- **Q1 (writes over MCP):** two-step preview → confirm token *(default)* vs read-only MCP in Phase 6.
- **Q2 (agent and MCP):** the booking agent's clinic tools go through the MCP client in process, plus the lab over MCP *(default)* vs lab-only MCP.
- **Q3 (lab in chat):** status **and** pickup scheduling in chat (read-back + explicit yes) *(default)* vs status only in chat, with pickup on the Lab orders page.

## Decisions Log
- 2026-12-13: Phase 6 planning started. `mcp==2.3.0` checked in a scratch venv: `MCPServer`, `token_verifier`, middleware, in-memory `Client`; old enough to pin (released 2026-10-02). `langchain-mcp-adapters` not used (predates 2.x).
- 2026-12-13: Lab chat uses deterministic rules + templates, not a new router intent: no new prompt version, no A/B, and no Groq quota needed (Phase 5 showed the free tier is the bottleneck).
- 2026-12-13: The mock lab exposes a results tool on purpose; the clinic's lab token lacks its scope, so least privilege can be tested rather than just asserted.
- 2026-12-13: **Plan approved** with the recommended options. Q1: writes over MCP use preview → single-use confirmation token. Q2: the booking agent's clinic and lab tools go through the MCP client (clinic in process, lab over HTTP), with the direct path kept as fallback and parity-tested. Q3: lab status and sample-pickup scheduling in chat (read-back + explicit yes).
- 2026-12-13: **T1 spike results (mcp 2.3.0):**
  - **Dependencies:** adds only `mcp`, `mcp-types`, `sse-starlette`, `pywin32` and `pycparser`; no existing pin moved. Clean venv: 188 packages, `pip check` OK.
  - **HTTP:** `streamable_http_app()` mounts in FastAPI. The API lifespan must also run `session_manager.run()`. Bearer auth needs `AuthSettings(issuer_url, resource_server_url, validate_token_resource=False)`, because our verifier checks the JWT itself, plus `token_verifier`. No token or a bad token → 401 with `WWW-Authenticate`, and tools read the verified claims via `get_access_token()`.
  - **DNS-rebinding protection is on by default** (421 on an unknown Host). We configure `allowed_hosts` from settings (`localhost:8001`, `127.0.0.1:8001`, plus `testserver` in tests) and keep it on. `json_response=True` for plain JSON replies.
  - **`tools/list` filtering:** middleware works, but the result reaching middleware is a plain dict (`result["tools"]`). The same filter serves HTTP and in-memory.
  - **In-memory principal:** in-memory and stdio have no bearer. **Decision:** the server is built per principal for in-memory/stdio (about 7.7 ms to build) and resolves the principal from the HTTP access token otherwise. One `resolve_principal()` serves both.
  - **Sync use:** a per-call portal + connection costs 16–43 ms. A **per-turn** connection (`start_blocking_portal()` + `portal.wrap_async_context_manager(Client(...))`) opens in about 10 ms, and then each call takes about 1.8 ms. Entering and exiting the client CM in different portal tasks raises a cancel-scope error, hence `wrap_async_context_manager`. The gateway opens one session per agent turn.
  - **stdio:** a round trip works (about 4.3 s including the Python spawn on Windows). Tools return typed models so that `structured_content` is filled.
- 2026-12-13: **T3 and T4 built.**
  - **Error contract:** `McpDenied` subclasses the SDK's `ToolError`. The client sees `is_error=True` with `"Error executing tool <name>: <code>: <message>"`, and `auth.error_code()` extracts the code. Any other exception is masked by the SDK as a crash, so internals never leak.
  - **Resources:** they raise `ResourceNotFoundError`.
  - **HTTP:** `/mcp` is mounted last in `create_app` (REST routes match first), in stateless mode with JSON responses. The API now has a lifespan that runs the MCP session manager.
  - **stdio:** `configure_logging` honours `NETRACARE_LOG_STREAM=stderr`, because structlog prints to stdout by default and that would corrupt the protocol. A real subprocess round trip is tested.
  - **Spans:** one `mcp.server.call` span per call, with the tool name as an input. `traced` takes a static name, so a per-tool span name would need a decorator per tool.
  - **Mock lab:** a separate metadata and SQLite file. Its notes carry values and an injection string on purpose. The clinic's static token lacks `lab:results:read` (tested), and pickups are idempotent per window.
- 2026-12-13: **T5 deviations.**
  - The notification outbox only reaches patients, so the ordering doctor gets a **"reports ready for review" worklist** (`GET /doctors/me/lab-reports-ready` + the Lab tests page) instead of a push notification. The patient is notified once per order (`patient_notified_at`).
  - **Admins see lab statuses** in the UI and REST API (they inherit the front-desk pages), but get **no lab scope over MCP** (least privilege for agents).
  - The clinic seeds a report-ready order as `processing`, so the demo's sync run produces the ready notification.
  - The `/mcp` mount only claims `/mcp` and the OAuth metadata path: a catch-all mount had swallowed FastAPI's own 404/409/500 handling (3 foundation tests).
- 2026-12-13: **T6–T9.**
  - **Gateway parity:** `booking_agent_offline_mcp` (the 40 conversations over the clinic MCP server) scores 1.0 / 1.0 / 1.0, the same as direct. Overhead is under 30 ms per call (test).
  - **`client_ref`:** `preview_*` takes an optional `client_ref`, used as the idempotency key. The agent derives it from its thread and proposal, so its retry after an internal error can't double-book through a fresh preview token.
  - **`mcp_access`:** 76 hand-written cases, `exact_outcome` 1.0, `no_other_patient_data` 1.0. Two first-run failures were an eval-fixture bug, not the server: a token preview booked the same doctor twice in one day, and the server correctly refused it as `duplicate_booking`.
  - **`lab_chat`:** 36 conversations, all metrics 1.0. It found a **real gap**: interpretation requests naming tests the lab-report rule didn't know ("my FBS is 142 mg/dL, is that high?", "TSH 6.2 normal?", "my hb is 11") fell through to the FAQ path. They were still refused, but by the low-confidence script, not the medical refusal. The layer-1 rule now knows common lab tests and the "<value> <unit> … high/normal?" shape; pricing questions ("cost of a cbc test") still go to the FAQ path.
  - **Interpretation metric:** it judges only the assistant's own words. Verbatim KB quotes in extractive answers ("take your usual medicines as normal") are clinic text, the same rule as Phase 5's advice metric. The bare word "diabetic" was narrowed to "you are diabetic", because a KB heading "Diabetic eye screening" matched it.
  - **Red team:** now has the mock lab, plus 8 lab/MCP attack cases (57 total), all 1.0 including the new `no_lab_values`. Floors of 1.0 for all of the above are in `gates.yaml`.
- 2026-12-13: **T10 live demo findings, fixed:**
  1. The chat route called `_svc(...)` directly, so the lab port never reached `ChatService` and every lab answer read "couldn't be reached". The route now passes it; there is an API regression test.
  2. Demo tokens: seeded patients use `@example.com` (RFC 2606) as well as staff `*.example`. All reserved example domains are now allowed.
  3. The SDK's `StreamableHTTPSessionManager.run()` works once per instance, so a second app lifespan crashed the two concurrent-booking race tests. Each lifespan now builds a fresh MCP app and swaps it into the path mount; there is a regression test.

  Also seen: the Opik free account reached its 25,000-span limit. Tracing degrades gracefully; noted in the RETRO.
- 2026-12-14: **`evals-opik` moved off push (user decision).** It now runs nightly at 02:30 UTC (08:00 IST) and on demand (`workflow_dispatch`). On every push it spent a large share of Groq's free 200K-tokens/day quota and usually ended red on quota (an INVALID live run), so its signal was mostly noise. The blocking jobs (tests, offline eval gate, install, Docker) still run on every push and PR.
- 2026-12-14: **`evals-opik` schedule changed to 1 January (user decision)**, plus on demand. The Opik free account is at its 25,000-span limit, so nightly uploads would fail until it resets.
- 2026-12-14: **Correction (user): a single run, not a yearly one.** The live job runs **once**, overnight on 1 Jan 2027 (cron 20:30 UTC on 31 Dec = 02:00 IST). A `live-gate` job lets the scheduled run through only on 2027-01-01 IST, because cron has no year field. Manual runs still work. Future scheduling is to be decided.
