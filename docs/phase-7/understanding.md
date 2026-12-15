# Phase 7: Understanding (hardening, improvements, portfolio polish, deployment)

> Scratchpad. Messy is fine. The dated Decisions Log at the bottom is append-only.

## 1. What the brief asks for (restated)

1. **Implement the selected improvements** from the brief's list of 14 (you pick; see §3).
2. **Security review.**
3. **Load test.**
4. **README with architecture diagrams.**
5. **Demo video script.**
6. **Deployment.** Per the global plan: Render's **native Python runtime** (no Docker), with two web services (API + Streamlit UI), a database, env vars and secrets set in the Render dashboard, `alembic upgrade head` before each deploy, and live URLs smoke-tested.

Global exit criteria ([plan.md](../plan.md)):
- the security checklist done;
- a load-test report;
- the README with diagrams;
- the demo script;
- the `render.yaml` blueprint;
- live URLs smoke-tested.

Corner cases owned here ([task.md tracker](../task.md)):
- rate limiting, abusive users, cost runaway;
- PII in logs and traces (with Phase 5's checks);
- LLM outage (with Phase 5's `chat_outage` gate).

## 2. The deployment constraint (checked 2026-12-14)

Render's free tier, from its own docs:
- **Web services:** 512 MB RAM and 0.1 CPU; **no persistent disk**, so local files are lost on every restart or redeploy; they sleep after about 15 minutes idle; one instance.
- **Free Postgres:** 1 GB, **expires on a 30-day cycle**, no backups.
- **Persistent disks:** paid instances only.

What that means for NetraCare today:

| Today (local) | On a free web service |
|---|---|
| SQLite file `data/netracare.db` | lost on restart → needs **Postgres** (or a paid disk) |
| Chroma vectors on disk; fastembed bge-small (about 130 MB) + onnxruntime in memory | memory at risk inside 512 MB next to FastAPI, LangGraph and the MCP SDK; vectors lost on restart |
| LangGraph checkpoints in `data/agent_checkpoints.db` | lost on restart → a Postgres checkpointer, or accept that a booking flow resets on restart |
| Mock lab DB `data/lab_partner.db` (a separate service) | a third service, or a built-in demo mode |
| In-process rate limiters | fine with one instance; a shared store only if we scale |

So "deploy to Render" is really a choice between three paths (**Q1**):
- **A. Free tier + Render Postgres** *(recommended for a portfolio demo)*:
  - make the app Postgres-capable (SQLite stays for local and tests);
  - a "lite" retrieval mode if memory needs it: BM25-only with vectors off, its recall measured by `rag_retrieval`;
  - the mock lab runs inside the API process (demo mode).

  Cost: $0. Caveats: cold starts of about 30–60 s, and the free DB must be recreated every 30 days (a reseed script makes that one command).
- **B. Paid Starter instances + a persistent disk, keep SQLite**: the least code change and full features, but about $7 per service per month plus the disk, on your card.
- **C. Blueprint only:** I write and locally verify `render.yaml` and a production-settings run; you deploy later. No live URL in this phase (the exit criterion becomes "verified locally").

You must create the Render account, connect the GitHub repo and paste the secrets into the dashboard. I can't create accounts or handle your keys in an external dashboard. I prepare everything else and give you a click-by-click checklist.

## 3. Improvements (the brief's list; you pick)

| # | Improvement | Status | Size | Notes |
|---|---|---|---|---|
| 3 | Deterministic guardrail layer | ✅ done (Ph 2–6) | – | rules before and after the LLM, the advice filter |
| 4 | Confidence-based handoff | ✅ done (Ph 3) | – | low retrieval, frustration, staff takeover |
| 11 | Audit & compliance | ✅ mostly (Ph 1–6) | S | missing: **consent capture** at registration and chat start (proposed as part of hardening) |
| 12 | LLMOps maturity | ✅ mostly (Ph 2, 5) | – | registry, pins, budgets, admin analytics, drift |
| 1 | **Accessibility-first UI** (eye clinic!) | ❌ | M | high contrast, larger text, screen-reader labels, keyboard flow; TTS of replies through the browser's speech API (no cost) |
| 6 | **Reminders & pre-visit prep** | ❌ | M | scheduled job: 24 h / 2 h reminders through the outbox; dilation ("bring a driver"), fasting and contact-lens texts from the KB prep docs per procedure; deterministic, no LLM |
| 8 | **Doctor handoff brief** | ❌ | M | before each visit, a structured intake: reason given, red-flag history, prior visits, lab statuses; patient-reported only, clearly labelled; deterministic, no LLM |
| 5 | Smart waitlist & auto-fill | ❌ | M | waitlist per doctor and day; a cancelled slot is offered to the next patient, with staff approval |
| 10 | Insurance / cost estimator | ❌ | S | from the versioned price list + insurer list; "estimate only" disclaimer |
| 7 | No-show risk scoring | ❌ | S | heuristic score → extra reminder / staff hint; needs #6 |
| 9 | Post-visit follow-up & feedback | ◐ KB gaps done | S | satisfaction survey + follow-up nudge through the outbox |
| 2 | Multilingual (Hindi/Kannada) | ❌ | L | LLM-heavy (Groq quota), translated KB answers with citations; big eval surface |
| 14 | Staff copilot | ❌ | L | LLM drafts for the front desk; quota-heavy |
| 13 | Synthetic red-team generator | ❌ | M | the hand-written sets are the source of truth; generated cases would need review |

**Recommended set:** **1, 6, 8**, plus consent capture (the gap in #11).
- They fit an eye clinic and show well in a demo.
- They're deterministic, so they need no Groq quota (the free tier is the bottleneck).
- They're testable with the existing harness.

**#5 and #10** are good add-ons if you want more. **#2 and #14** are big and quota-heavy; I'd leave them out.

## 4. Hardening (always in scope)

- **Security review** (OWASP-style checklist, recorded in `docs/security.md`):
  - authn/authz: re-run the permission matrix and MCP scopes;
  - secrets: the guard test, `assert_safe_secrets`, no secrets in logs;
  - injection: SQL via the ORM only, prompt injection via the red team;
  - CORS, security headers, rate limits, upload limits, dependency audit (`pip-audit`), PII in logs and traces, session/token lifetimes, the MCP rails.

  Findings are fixed or accepted with a reason.
- **Load test** (Locust, local, then against the deployment if A or B):
  - mix: anonymous FAQ chat, signed-in booking reads, availability, the staff dashboard;
  - target p95 latency and error rate at N users on the free tier's 0.1 CPU;
  - **LLM calls stubbed during the load test** (FakeProvider), so it costs no Groq quota and measures our code, not Groq;
  - report in `docs/phase-7/load_test.md`.
- **Cost runaway:**
  - budgets already exist (per conversation, daily, monthly);
  - add a global kill switch (`LLM_ENABLED=false` at runtime, admin-visible) and an alert when the daily budget is 80% used.
- **Opik span quota:** sampling for production traces (`OPIK_SAMPLE_RATE`), because the free 25K spans ran out in Phase 6.
- **Carry-overs worth taking:**
  - a faster test password-hash profile (the suite takes about 10 min);
  - front-desk patient-detail editing (Phase 1);
  - `.env` lab token documentation.

## 5. README & demo

- **README:** a rewrite as the portfolio front page. What NetraCare is; architecture (Mermaid: system, request flow with the safety layers, agent graph, MCP topology); a feature tour with screenshots from a demo run; how to run locally; eval results and safety gates; how deployment works; and the honest limitations.
- **`docs/demo_script.md`:** a 5–7 minute video script, shot by shot. Patient: FAQ with citations, hidden emergency, booking with HITL. Front desk: approvals. Doctor: visit summary and lab worklist. Admin: AI quality and skills. Then MCP from Claude Code, and the CI and eval gates.

## 6. Risks
| Risk | Mitigation |
|---|---|
| 512 MB RAM on the free tier | measure memory in a T1 spike; the lite retrieval mode (BM25-only) as a switch, with its recall measured |
| Postgres differences (locking, JSON, enums, partial indexes) | run migrations and the core API tests against Postgres in CI (a service container); SQLite stays the default locally |
| The free DB expires every 30 days | a one-command reseed; documented in the README |
| Cold starts (about 30–60 s) | documented; the UI shows "waking up" instead of an error |
| Scope creep from improvements | only the picked ones; each with tests + an eval or UI test |

## 7. Open questions (defaults assumed if you don't say otherwise)
- **Q1 (deployment path):** A free + Postgres *(default)* / B paid + disk / C blueprint only.
- **Q2 (improvements):** 1 + 6 + 8 + consent *(default)*; add 5 and/or 10 if wanted.

## Decisions Log
- 2026-12-14: Phase 7 planning started. Render free tier checked against Render's docs: 512 MB RAM / 0.1 CPU, no persistent disk, sleeps when idle; free Postgres is 1 GB and expires on a 30-day cycle.
- 2026-12-14: **Plan approved.** Q1: path A (free Render web services + Render Postgres). Q2: improvements **1** (accessibility), **6** (reminders & prep), **8** (doctor handoff brief), **5** (waitlist) and **10** (cost estimator), plus consent capture. Tasks for #5 and #10 added to task.md.
- 2026-12-14: **T1 spike results.**
  - **Memory** (Windows working set, one uvicorn process, LLM/Opik off): 157 MB at startup; **342 MB once fastembed bge-small and Chroma are loaded** (first chat); flat at 342 MB after 50 more chats and reads. That is about 67% of the free tier's 512 MB, so **full hybrid retrieval stays**. A `RAG_VECTORS=off` switch (BM25-only) will exist as a safety valve if Linux RSS differs.
  - **Postgres 17.7** (EDB portable binaries in the scratchpad, local only): **all six migrations apply unchanged**; seed and KB ingest work. Core flows over the API on Postgres all pass: login, availability, REST booking, a **10-patient race for one slot → exactly one 201 and nine 409s** (the partial unique index holds), chat FAQ, the emergency script, an agent booking over the MCP gateway, MCP preview → confirm, and idempotent re-confirm. Driver: `psycopg[binary]==3.3.10`.
  - **What still ties the app to local files** (T2):
    1. LangGraph checkpoints in a SQLite file → `langgraph-checkpoint-postgres` (3.3.0 on PyPI) when `DATABASE_URL` is Postgres;
    2. Chroma vectors on local disk → rebuilt on a fresh instance (`kb_chunks` is the source of truth), or pgvector;
    3. the mock lab's SQLite → an in-memory "embedded" lab mode on Render.
- 2026-12-14: **T2 done: Postgres-capable.**
  - **URLs:** `DATABASE_URL` accepts `postgres://` / `postgresql://` (normalised to `postgresql+psycopg://`).
  - **Agent checkpoints:** in Postgres (`langgraph-checkpoint-postgres`, a 1–3 connection pool with health checks) when the DB is Postgres. A booking flow survives a "restart" (a new checkpointer, same DB) in the integration test.
  - **Vectors:** an empty or stale vector store is **rebuilt from `kb_chunks`** at load (`RAG_REBUILD_ON_STALE`), with an optional background warm-up at startup (`RAG_WARMUP_ON_START`). `RAG_VECTORS=false` gives BM25-only with no model loaded.
  - **Lab:** `LAB_MODE=embedded` runs the mock lab in-process, still behind MCP and the clinic's scopes.
  - **Write locks:** no locking changes were needed. The partial unique index on held slots is what prevents double booking on Postgres (10-way race: one 201, nine 409s). `begin_write`'s `BEGIN IMMEDIATE` is SQLite-only, and Postgres row-level MVCC needs nothing extra there.
  - **CI:** a new `postgres` job runs a Postgres 17 service container (migrations + drift, seed, core flows, checkpoints).
- 2026-12-14: **T3 done: deployment ready.**
  - **Start-up:** free services have no shell or pre-deploy hook, so the API's start command runs `python -m netracare.deploy` first: migrate, seed **only an empty DB**, sync the KB rows (cheap embedder; real vectors are rebuilt by the API's startup warm-up). It is idempotent on SQLite and Postgres (a test, plus two runs on a fresh Postgres: 38 users and 77 chunks, then nothing new).
  - **Files:** `render.yaml` (Blueprint: free Postgres 17 + two free Python web services; secrets `sync: false`; JWT secret generated; deploys only after CI passes), `docs/deploy.md` (click-by-click), and `scripts/smoke_deploy.py`.
  - **Production rehearsal on local Postgres:** `ENVIRONMENT=production`, `postgres://` URL, embedded lab, startup warm-up and an empty Chroma dir. All 6 smoke checks pass, and `rag.vectors_rebuilt` fires at startup. The safety check rejected the dev-default demo password, as designed.
  - **The UI** shows "waking up" instead of an error while a sleeping free service starts.
  - **CI lesson:** a push without the full suite broke two blocking jobs. The self-heal changed the stale-store contract, and it also exposed a real bug: a *broken* (raising) store was "rebuilt" and reported healthy. Fixed: a broken store stays BM25-only; the two fallback tests now run with the self-heal off. From now on, the full suite runs before every push.
  - **The actual Render deploy** needs your Render account (`docs/deploy.md` step 2). It is the one remaining T11 item that needs you.
- 2026-12-14: **T4 done: security review** (`docs/security.md`, evidence per control).
  - **Dependency audit:** 48 advisories in 3 transitive packages, all **accepted with reasons**:
    - `chromadb`: server-only flaws, and we embed it;
    - `filelock`: local lock races; it can't be upgraded, because `opik` pins `litellm<1.106`, which pins `filelock<4`;
    - `orjson`: no fixed release; not called by our code.

    New gate `scripts/audit_deps.py` in CI: any advisory not in `security/audit-allowlist.txt` fails the build, and fixed ones are reported for removal.
  - **New controls:** security headers on every response (strict CSP, relaxed for `/docs`; HSTS in production); a 1 MB request body limit (Content-Length and streamed bytes; FastAPI turned a mid-stream error into a 400, so the body is buffered up to the limit and replayed); **consent required by the API** at registration, with the notice version in the audit log (a deviation from the planned `consents` table: the immutable audit log already is the record); a PII-in-logs test at DEBUG level.
  - **Code review:** raw SQL only as fixed constants; no HTML rendering of untrusted text.
- 2026-12-14: **T5 done: ops hardening.**
  - **Runtime LLM kill switch:** `GET/POST /admin/llm-switch` (admin, reason required) plus a toggle on the AI usage & quality page. Off means every feature gets the disabled provider and falls back (tested: a chat turn makes zero LLM calls). The state lives in the audit log (the latest `admin.llm_switch` event), so it survives restarts and redeploys and is attributed. No new table.
  - **Budget warning:** at `BUDGET_WARN_RATIO` (0.8) of the daily budget, a `llm.budget_warning` log line once per day, plus an admin banner.
  - **Trace sampling:** `OPIK_SAMPLE_RATE`, decided once per HTTP request from the request id (a request is traced whole or not at all); jobs and evals are always traced; 0.1 on Render.
  - **Faster tests:** a cheaper scrypt work factor for hashes created in tests. Verification uses the cost stored in each hash, so production is unchanged.
- 2026-12-15: **T6–T8 done: the five improvements**, all deterministic (no Groq quota).
  - **#10 cost estimator:** `GET /estimate/catalog` and `GET /estimate`, public. Prices come from the **current** price-list chunks (a test proves the superseded 2025 price never appears); per-eye × eyes; insurers from the insurance document; coverage worded only as the KB words it; every response carries an "estimate only" disclaimer. A panel on Book a visit.
  - **#6 reminders and prep:** week-ahead (only when early prep is needed: the contact-lens pause), 24 h and 2 h reminders through the outbox, idempotent per appointment and kind, confirmed visits only. Prep text comes from the KB prep docs (dilation → driver and sunglasses; surgery consults and cornea → lens pause).
  - **Background jobs:** Render's free tier has no cron, so `JOBS_INTERVAL_MIN` (15 on Render, 0 locally) runs reminders, overdue notices and the lab sync in an API daemon thread, each job isolated.
  - **#8 doctor briefs:** `GET /doctors/me/briefs?day=` plus a Visit briefs page. The patient-reported reason is labelled as such; red flags as levels, codes and dates only; prior visits; no-shows; lab statuses; approval reasons. Own appointments only.
  - **#5 waitlist:** migration 0007 `waitlist_entries`. Patients join (doctor or specialty, date range); the front desk sees matching free times and clicks Offer (the staff approval, notified, held 2 h); the patient accepts and the booking goes through `BookingService`. An expired offer or a slot taken meanwhile puts the entry **back in line**: the error keeps that change (`commit=True`), a bug caught by the tests. Blank `doctor_id` means any doctor of the specialty (a foreign-key error caught by the tests).
  - **#1 accessibility:**
    - native light and dark themes, both **≥ 7:1 (WCAG AAA)** for body text, enforced by a test;
    - a larger-text toggle (static CSS, requested by the improvement);
    - read-aloud through the browser's speech synthesis, via a constant script that reads the latest reply already on the page (no untrusted text in JavaScript, per the Streamlit docs' warning).

    Verified in the real runtime with Streamlit's agent API: app ready, toggles applied, clean console. Preferences last for the browser session; per-user persistence is a carry-over.
- 2026-12-15: **T9 done: load test** ([load_test.md](load_test.md)).
  - **Deviation:** an async `httpx2` load generator (`tests/load/loadtest.py`) instead of Locust. It does the same job (weighted scenarios, a ramp, p50/p95/p99 and errors per endpoint) without adding gevent and Flask to the dependency-audit surface.
  - **Postgres:** 10 → 25 → 50 users with **0 errors**; about 58 req/s on one laptop worker, CPU-bound (latency grows evenly once saturated). Estimate for Render free (0.1 CPU): about 5 req/s.
  - **SQLite:** single-writer contention. Chat writes return `503 database_busy` from 10 users, and at 50 users everything queues at the 10 s busy timeout. Accepted: SQLite is for development only, and the deployment is Postgres. Listed under limitations.
- 2026-12-15: **T10 done: README and demo script.**
  - The README is rewritten: feature tour by role, three Mermaid diagrams (architecture, one chat turn, preview → confirm), safety design, results, quick start, deployment, limitations and a docs map.
  - [demo_script.md](../demo_script.md): 14 shots in about 8 minutes, with seeded logins and fallbacks.
  - **Deviation:** no screenshots in the README. They go stale with every UI change and add binary weight to the repo; the demo script covers the tour. They can be added from the live deployment later if wanted.
  - The coverage figure stays out of the README until T11 measures it.
