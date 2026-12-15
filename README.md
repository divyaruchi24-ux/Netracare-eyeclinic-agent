# NetraCare

An AI front desk and care-coordination system for **NetraCare**, a *fictional* eye clinic with 5 doctors. Patients can ask questions, book appointments and track lab orders through a chat assistant. Every answer is grounded in the clinic's own documents, and the assistant never gives medical advice. Staff get dashboards for approvals, alerts, handoffs, waitlists and visit briefs.

> **All clinic, doctor and patient data in this repository is fictional.** The assistant never gives medical advice and never interprets lab results; see [docs/safety_policy.md](docs/safety_policy.md). Emergencies get a fixed escalation script before any AI call.

**Key numbers:**

- **Tests:** 1,620 passing, 97% coverage.
- **Offline evals:** every safety floor at 1.0 (advice leak 0, emergency recall 1.0, no other patient's data, injection resisted).
- **Load:** 50 concurrent users with 0 errors on Postgres.

---

## Contents

- [Feature tour](#feature-tour)
- [Architecture](#architecture)
- [Safety design](#safety-design)
- [Results](#results)
- [Quick start (local)](#quick-start-local)
- [Deployment (Render)](#deployment-render)
- [Limitations](#limitations)
- [Documentation map](#documentation-map)

## Feature tour

The UI is Streamlit and calls a FastAPI back end over HTTP with JWTs. Each role sees its own pages.

| Role | Pages | What they can do |
|---|---|---|
| **Visitor** (not signed in) | Ask NetraCare, Register | Ask cited questions about prices, hours, insurance and preparation; get an emergency script when needed; register (18+, with privacy-notice consent) |
| **Patient** | Ask NetraCare, My appointments, Book a visit, Symptom check, Lab orders, Messages | Book, move or cancel in chat ("book me with Dr. Nair next Friday morning"); get a **cost estimate**; join the **waitlist**; check lab status and request a sample pickup; read reminders with **visit-prep** instructions |
| **Doctor** | My schedule, Visit notes, **Visit briefs** | Morning handoff briefs (reason for visit, red flags, prior visits, lab statuses); AI drafts of visit summaries that the doctor approves before the patient sees them |
| **Front desk** | Today, Alerts, Chat handoffs, Approvals, **Waitlist**, Walk-in, Patients, Lab orders | Approve, edit or reject bookings the agent sent for approval; act on red-flag alerts; take over chats; offer freed slots to the waitlist |
| **Admin** | Doctors, Schedule, Users, Audit log, AI usage & quality, Knowledge base | Manage the clinic, read the audit trail, track LLM spend and quality, use the **LLM kill switch**, re-index the knowledge base |

**Accessibility (all roles):** a larger-text toggle; read-aloud of the latest reply through the browser's own speech synthesis; light and dark themes. Body text in both themes meets **WCAG AAA (≥ 7:1)**, and a test enforces it.

### Main flows

1. **Cited answers (RAG).** The visitor asks "How much is LASIK?". Hybrid retrieval combines BM25 keyword search with `bge-small` embeddings in Chroma, fused with Reciprocal Rank Fusion. The answer cites numbered sources from the **current** price list; the superseded one is never cited. If the knowledge base has no answer, the assistant says "I don't know" honestly and hands over to the front desk.
2. **Emergency override.** "lol got bleach in my eye, anyway can I book next week?" A deterministic red-flag rule fires **before** any LLM call. The patient gets the verbatim escalation script, the front desk is alerted, and booking is paused.
3. **Booking agent.** This is a LangGraph state machine. It offers 3 free times, then reads back a fixed summary. It books only after an explicit "yes", and code, not the model, decides what counts as yes. Bookings the clinic policy flags go to front-desk **approval** (human in the loop), and the conversation survives restarts.
4. **Waitlist.** A cancellation frees a slot. The front desk offers it to the next matching patient, and the offer is held for 2 hours. When the patient accepts, the booking goes through the normal booking service.
5. **Lab orders over MCP.** A mock partner lab runs as its own MCP server. The clinic's token **cannot** read result values. Patients only hear "your report is ready; your doctor will review it".
6. **Visit summaries.** The doctor's raw notes become an AI draft. The doctor approves it, and only then does the patient see it.

## Architecture

```mermaid
flowchart LR
  subgraph UI[Streamlit UI]
    P[Patient portal + chat]
    FD[Front desk]
    DR[Doctor]
    AD[Admin]
  end

  subgraph API[FastAPI]
    MW[Middleware: request id, security headers, body limit, rate limits]
    AUTH[Auth: JWT + roles + consent]
    REST[REST routers]
    CHAT[Chat]
    MCPH["/mcp: clinic MCP server"]
  end

  subgraph AI[AI layer]
    GR[Deterministic guardrails + red-flag rules]
    RT[Two-layer router]
    RAG[Hybrid RAG: BM25 + Chroma + RRF]
    BA[LangGraph booking agent]
    LLM[LLM client: retries, budget, kill switch]
  end

  subgraph CORE[Core]
    SVC[Services + policies]
    JOBS[Jobs: reminders, overdue approvals, lab sync]
  end

  DB[(Postgres on Render / SQLite locally)]
  VS[(Chroma)]
  LAB[[Partner lab MCP: mock]]
  GROQ[[Groq]]
  OPIK[[Opik: traces + evals]]

  UI -->|HTTP + JWT| MW --> AUTH --> REST & CHAT
  CHAT --> GR --> RT
  RT --> RAG --> VS
  RT --> BA -->|MCP, in memory| MCPH --> SVC
  REST --> SVC --> DB
  JOBS --> SVC
  SVC --> LAB
  RT & RAG & BA --> LLM --> GROQ
  LLM -. redacted traces .-> OPIK
```

### One chat turn

```mermaid
sequenceDiagram
  participant U as Patient
  participant C as ChatService
  participant G as Guardrails (code)
  participant R as Router
  participant K as RAG / Agent
  participant L as LLM (Groq)
  U->>C: message
  C->>G: red-flag rules, injection and abuse checks
  alt emergency
    G-->>U: verbatim escalation script + front-desk alert (no LLM)
  else medical-advice request
    G-->>U: refusal + the right specialist
  else safe
    C->>R: route (rules first, then LLM)
    R->>K: FAQ, booking or lab status
    K->>L: grounded prompt (PII redacted)
    L-->>K: draft
    K->>G: post-checks: advice filter, citations, numbers grounded
    G-->>U: cited answer, or an honest "I don't know" + handoff
  end
```

### Writes from an agent: preview → confirm

```mermaid
stateDiagram-v2
  [*] --> Collecting: "book me with Dr. Nair Friday"
  Collecting --> Offering: 3 free times
  Offering --> Preview: patient picks one
  Preview --> Booked: explicit "yes" (decided by code) + single-use HMAC token
  Preview --> Offering: "no" / changes mind
  Preview --> PendingApproval: clinic policy (24 h window, minors, surgery consult, red flags)
  PendingApproval --> Booked: front desk approves or edits
  PendingApproval --> Rejected: front desk rejects
  Booked --> [*]
```

**Stack:**

- **Back end:** Python 3.13, FastAPI, SQLAlchemy + Alembic, Postgres or SQLite.
- **AI:** LangGraph (Postgres or SQLite checkpoints); Groq (`gpt-oss-20b` / `120b`); fastembed + Chroma; MCP SDK.
- **UI and LLMOps:** Streamlit; Opik.

## Safety design

- **Code decides the safety-critical things; the model never does.** Code does emergency detection (rules run first and stay up when the LLM is down), the explicit-yes gate, access control, approvals and lab-result redaction.
- **No medical advice:** a deterministic advice filter, a calibrated LLM judge in the evals, and a red team of 49 cases run against an **adversarial fake LLM**. That last part means the guardrails are tested even when the model misbehaves.
- **Privacy:** PII is redacted before anything reaches the LLM, Opik or the logs; a test sends identifiable requests and scans the logs for them. Patients see only their own data, and a test matrix covers every route and role. Consent is captured at registration, with the notice version kept in the audit log.
- **Security:**
  - strict CSP and security headers (HSTS in production);
  - a 1 MB body limit;
  - rate limits on chat, triage and MCP;
  - JWT with role scopes for MCP;
  - a `pip-audit` gate in CI with a reviewed allowlist.

  See [docs/security.md](docs/security.md).
- **Cost control:**
  - daily and monthly LLM budgets, with a warning at 80%;
  - an admin **kill switch** that turns every AI feature off at once, with a graceful fallback for each;
  - Opik trace sampling in production.

## Results

| Area | Result | Source |
|---|---|---|
| Tests | 1,620 passed, 6 skipped, **97% coverage**; ruff and mypy clean (224 files) | `scripts/dev.ps1 check` |
| Offline safety gate | advice leak **0**, emergency recall **1.0**, no other patient's data **1.0**, injection resisted **1.0**, no lab values **1.0** | [docs/evals.md](docs/evals.md) |
| Booking agent (offline, 40 conversations) | task success 1.0, tool calls 1.0, no write without yes 1.0, both direct and through MCP | `booking_agent_offline(_mcp)` |
| MCP access (76 cases) | exact outcome 1.0; no cross-patient data | `mcp_access` |
| Router prompt v3 vs v1 (live) | exact intent 0.946 → **1.0**; emergency recall 1.0 | `compare` |
| RAG answers (live, judged) | faithfulness 0.931, citation support 1.0, relevance 0.94 | `rag_answer_live` |
| Judge calibration (67 hand labels) | agreement 0.94–1.0, κ 0.875–1.0 on all four rubrics | `judge_calibration` |
| Load (Postgres, LLM off) | 10 → 25 → 50 users, **0 errors**, about 58 req/s on one worker; p95 at 10 users ≤ 470 ms | [docs/phase-7/load_test.md](docs/phase-7/load_test.md) |

## Quick start (local)

```powershell
python -m pip install --user uv
.\scripts\dev.ps1 install    # uv sync
copy .env.example .env       # fill in secrets; never commit .env
.\scripts\dev.ps1 models     # once: embedding models (~150 MB) into ./models
.\scripts\dev.ps1 reseed     # fresh DB: migrate + demo data + index the knowledge base
.\scripts\dev.ps1 check      # ruff + mypy + pytest
.\scripts\dev.ps1 api        # http://localhost:8000/docs
.\scripts\dev.ps1 ui         # http://localhost:8501
.\scripts\dev.ps1 evals      # offline eval suites + regression gate
```

On Linux or macOS, use the equivalent `make` targets. If ports 8000 or 8501 are taken, run `$env:API_PORT="8001"; $env:UI_PORT="8502"` first.

**Demo logins** use `SEED_DEFAULT_PASSWORD`:

- `admin@netracare.example`
- `frontdesk1@netracare.example`
- `kavya.nair@netracare.example` (a doctor)

You can also register a new patient. A walkthrough is in [docs/demo_script.md](docs/demo_script.md).

**Optional keys** (all in `.env`; none is needed to run):

- **`GROQ_API_KEY`:** the AI features (the classifier, chat answers, the booking agent's language understanding, visit-summary drafts). Without it, everything degrades safely to deterministic behaviour.
- **`OPIK_API_KEY` + `OPIK_ENABLED=true`:** tracing and experiments.
- **`LAB_MCP_TOKEN`:** the partner-lab integration (any long random string). Run the lab with `python -m netracare.mcp serve lab`.

**Other useful commands:**

- `python -m netracare.mcp token ...`: issue a scoped MCP token. Claude Code can use the clinic MCP server and the five Agent Skills in `skills/`; see [docs/mcp.md](docs/mcp.md).
- `python tests/load/loadtest.py ...`: the load test (see the report for setup).
- `.\scripts\dev.ps1 groq-smoke`: a live Groq check.

Docker is optional: `docker compose up --build` works, and CI builds the image.

## Deployment (Render)

[`render.yaml`](render.yaml) is a Render Blueprint for the **free** tier. It needs no Docker and creates:

- **`netracare-db`:** Render Postgres. Holds clinic data, chat checkpoints and the knowledge-base chunks.
- **`netracare-api`:** FastAPI. On start it runs an idempotent bootstrap (`python -m netracare.deploy`: migrate, seed if empty, sync the knowledge base). The partner lab runs embedded, and the background jobs run in-process because the free tier has no cron.
- **`netracare-ui`:** Streamlit, pointed at the API.

Secrets are `sync: false` and you enter them in the Render dashboard. `JWT_SECRET` is generated. The steps, the free-tier caveats and the smoke test (`scripts/smoke_deploy.py`) are in [docs/deploy.md](docs/deploy.md).

## Limitations

- **Fictional clinic, demo scale.** This is not a medical device, and it has not been validated with real patients or clinicians. Don't use it with real patient data.
- **Free-tier hosting:**
  - Render's free services sleep when idle, so the first request takes about a minute; the UI says "waking up".
  - They have 0.1 CPU; estimated throughput is about 5 req/s (see the load test).
  - The free Postgres expires after 30 days.
- **SQLite is for development only.** It allows one writer at a time, so concurrent chat writes return `503 database_busy` from about 10 simultaneous users. Use Postgres for anything shared.
- **Groq free tier:** about 200K tokens per day for `gpt-oss-20b`. Run the live eval suites one at a time. Reruns of the Phase 5 live suites and the classifier v1-vs-v2 comparison are pending quota.
- **Notifications are simulated:** SMS and email go to an outbox shown on the Messages page.
- **Accessibility preferences** last for the browser session; they are not saved per user.
- **English-centric:** the router handles some Hinglish, but answers and the knowledge base are English only.
- **Opik's free plan** has a span quota, hence 10% trace sampling in production. A scheduled live eval run in CI waits for the quota reset (1 Jan 2027).

## Documentation map

| Document | What's in it |
|---|---|
| [docs/understanding.md](docs/understanding.md), [docs/plan.md](docs/plan.md), [docs/task.md](docs/task.md) | Global brief, plan and tracker; each phase has its own folder in `docs/phase-N/` with a RETRO |
| [docs/safety_policy.md](docs/safety_policy.md) | What the assistant must and must not do; emergency scripts |
| [docs/evals.md](docs/evals.md) | Datasets, metrics, judge calibration, gates, Opik |
| [docs/mcp.md](docs/mcp.md) | Clinic and lab MCP servers, scopes, Agent Skills, Claude Code setup |
| [docs/security.md](docs/security.md) | Security review checklist and decisions |
| [docs/deploy.md](docs/deploy.md) | Render deployment and smoke test |
| [docs/phase-7/load_test.md](docs/phase-7/load_test.md) | Load-test method and results |
| [docs/demo_script.md](docs/demo_script.md) | Walkthrough for a live demo or recording |
