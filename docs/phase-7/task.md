# Phase 7: Tasks (exact changes; refined after Q1/Q2)

Paths are relative to the repo root. Verify each group with `.\scripts\dev.ps1 check`. Load tests and live deployment checks are opt-in (marked `live`).

## T0. Planning
- [x] `docs/phase-7/understanding.md`, `plan.md`, `task.md`
- [x] User approval: "Approve Phase 7 plan?" (2026-12-14; Q1 A: free Render web services + Render Postgres; Q2: improvements 1, 6, 8, 5 and 10, plus consent capture)

## T1. Spike: memory + Postgres (results → Decisions Log)
- [x] Measure API RSS after startup, after first chat (models loaded), and after 50 mixed requests; compare with 512 MB. Decide on lite retrieval (`RAG_VECTORS=off`) and its `rag_retrieval` recall cost.
- [x] Postgres: `alembic upgrade head` + seed + API smoke on a local Postgres (portable binaries) or a CI service container; list incompatibilities.

## T2. Postgres-capable (path A)
- [x] `db/session.py`: engine options per dialect; write transactions as `SERIALIZABLE`/row locks on Postgres where SQLite used `BEGIN IMMEDIATE`; the booking race tests on both engines.
- [x] Migrations verified on Postgres (enums, JSON, partial unique index, batch ops).
- [x] Agent checkpointer: `langgraph-checkpoint-postgres`, or a documented reset; vectors rebuilt from `kb_chunks` at startup (or BM25-only).
- [x] CI job `postgres`: service container, migrations, the API + booking-race tests.

## T3. Deployment
- [x] `render.yaml`:
  - API web service: build `pip install -r requirements.txt`; pre-deploy `alembic upgrade head`; start `uvicorn --factory netracare.api.main:app_factory`; health check `/health`.
  - UI web service: `streamlit run`.
  - Database.
  - Env groups: secrets marked `sync: false`, set in the dashboard.
- [x] Production profile: `ENVIRONMENT=production` refuses default secrets (exists); `MCP_ALLOWED_HOSTS` and CORS from the Render hostnames; `LAB_MODE=embedded` runs the mock lab in-process for the demo.
- [x] `python -m netracare.seed --reset --summary` documented as the 30-day re-create step; UI "waking up" message on connection errors.
- [x] `docs/deploy.md`: click-by-click (create account, connect repo, Blueprint, paste secrets, first deploy, reseed, smoke test).

## T4. Security review
- [x] `docs/security.md`: checklist (authn/z, sessions, secrets, injection, XSS in Streamlit markdown, CORS, headers, rate limits, size limits, dependencies, logging/PII, MCP rails, LLM-specific risks), each item → evidence (test / code) or fix.
- [x] `pip-audit` (dev dep) in CI; fix or document findings.
- [x] Security headers middleware (CSP for the API, `X-Content-Type-Options`, `Referrer-Policy`, HSTS in production); request body size limit.
- [x] Consent capture: **required by the API** at registration (`accept_privacy_notice`), the notice version + time in the immutable audit log, UI checkbox wording covers the AI notice; the chat footer already shows the AI notice on every page. (No separate `consents` table: the audit log is the record.)
- [x] PII spot check: a script scanning logs/ledger/traces for seeded patient names/emails/phones (expects zero).

## T5. Ops hardening
- [x] Runtime LLM kill switch (`GET/POST /admin/llm-switch`, admin UI toggle); all features degrade as in the `chat_outage` gate.
- [x] Daily budget 80% alert (front-desk alert + admin banner), once per day.
- [x] `OPIK_SAMPLE_RATE` (default 1.0 locally, 0.1 in production) applied to production traces, never to eval runs.
- [x] Faster test password-hash profile (test settings only).

## T6–T8. Improvements (Q2: 1, 6, 8, 5, 10)
- [x] **#1 Accessibility:** a theme (high contrast, large text) toggle persisted per user; ARIA/alt text where Streamlit allows; keyboard-first flows; "Read aloud" button (browser speech synthesis) on chat replies; UI tests.
- [x] **#6 Reminders & prep:** `jobs reminders` (24 h and 2 h before; idempotent per appointment and kind); prep texts from KB prep docs by procedure/appointment type (dilation → driver, contact-lens pause, fasting); outbox templates; tests + eval cases for the right prep per type.
- [x] **#8 Doctor handoff brief:** `GET /doctors/me/briefs?date=` → per appointment: reason (patient-reported, labelled), triage history (levels and dates, no free text beyond the reason), prior visits, lab statuses, approval notes; doctor UI page; no LLM; tests including cross-doctor access.

- [x] **#5 Smart waitlist:** `waitlist_entries` (patient, doctor or specialty, date range, created); on a cancellation, the next matching entry gets an offer notification and a staff approval request ("offer slot to waitlist"); an accepted offer books through `BookingService` (explicit yes in chat or the UI button); tests.
- [x] **#10 Cost estimator:** `GET /estimate?procedure=&insurer=` from the **current** price list + accepted-insurer list, always labelled "estimate only, final cost confirmed by the front desk"; chat pricing answers link to it; superseded prices never used (test); UI widget on Book a visit.

## T9. Load test
- [x] `tests/load/loadtest.py` (async `httpx2` generator instead of Locust, see Decisions Log): scenarios (anonymous FAQ chat, patient reads, availability, staff dashboard, MCP reads); LLM off (`LLM_ENABLED=false`).
- [x] `docs/phase-7/load_test.md`: setup, users/ramp, p50/p95/p99 and error rate per scenario, bottlenecks found and fixes.

## T10. Polish
- [x] README rewrite (diagrams, tour, results, limitations; screenshots dropped, see Decisions Log).
- [x] `docs/demo_script.md` (shot list, timings, lines).
- [x] Global docs (task.md tracker, plan, understanding).

## T11. Close-out
- [x] Requirements re-exported (unchanged); clean-venv install + `pip check`; `pip-audit` (0 new).
- [x] `.\scripts\dev.ps1 check` (97% coverage, 1,620 tests); offline gate exit 0; Postgres CI job green.
- [ ] Deploy (A/B) and smoke-test the live URLs; record them in the README.
- [ ] `docs/phase-7/RETRO.md`; commit `phase-7: ...`; push; CI green.
