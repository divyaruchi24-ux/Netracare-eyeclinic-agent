# Phase 7: Retrospective (Hardening & polish)

**Dates:** 2026-12-14 to 2026-12-15 · **Commits:** `66c8a59` (T1–T2), `297e922` (T3), `b5670c3` (T4–T8), `dc11fe0` (T9), `8bcbb9c` (T10), then the final `phase-7:` commit

## What shipped

### Postgres-capable deployment (Q1: free Render + Render Postgres)

**`DATABASE_URL` accepts Postgres.** These parts move into Postgres or self-heal:

- **Agent checkpoints:** `langgraph-checkpoint-postgres`, with a 1–3 connection pool.
- **Vector store:** a stale or empty Chroma store is rebuilt from `kb_chunks`. A broken store stays BM25-only. `RAG_VECTORS=false` is a memory safety valve.
- **Lab:** `LAB_MODE=embedded` runs the mock lab in-process, still behind MCP and the clinic's scopes.

All six migrations applied unchanged. A new CI `postgres` job runs migrations, a drift check, core flows and checkpoint restarts.

**Render kit:**

- [`render.yaml`](../../render.yaml): free Postgres 17 plus two free Python web services. Secrets are `sync: false`, and a deploy starts only after checks pass.
- `python -m netracare.deploy`: an idempotent bootstrap run on start (migrate, seed only an empty database, sync the KB). The free tier has no pre-deploy hook, hence this.
- [`docs/deploy.md`](../deploy.md) and `scripts/smoke_deploy.py`.
- A "waking up" message in the UI while a sleeping service starts.

### Security review ([`docs/security.md`](../security.md))

- **Dependency gate:** `pip-audit` in CI with a reviewed allowlist of 48 advisories in chromadb, filelock and orjson, each accepted with a reason. Any new advisory fails the build.
- **Headers:** a strict CSP and security headers, with HSTS in production.
- **Body limit:** 1 MB, with buffer-and-replay so the API answers 413 instead of 400.
- **Consent:** the API requires privacy-notice consent at registration, and the notice version goes into the audit log.
- **Privacy test:** a PII-in-logs test at DEBUG level.

### Ops hardening

- **LLM kill switch:** an admin API plus a UI toggle. Its state is the latest audit event, so it survives redeploys and records who changed it.
- **Budget:** a warning at 80% of the daily budget.
- **Tracing:** Opik sampling, decided once per request (10% on Render).
- **Background jobs:** they run in-process (reminders, overdue approvals, lab sync), because the free tier has no cron.
- **Faster tests:** a cheaper scrypt work factor in tests only.

### Improvements (Q2)

All five are deterministic, so they use no Groq quota.

- **#1 Accessibility:** light and dark themes, both WCAG AAA (≥ 7:1, enforced by a test); a larger-text toggle; read-aloud via a constant script that reads the reply already on the page.
- **#6 Reminders and visit prep:** reminders a week, a day and 2 hours ahead. The prep text comes from the KB; reminders are idempotent and go only to confirmed visits.
- **#8 Doctor handoff briefs:** `GET /doctors/me/briefs` and a Visit briefs page. A doctor sees only their own appointments.
- **#5 Waitlist:**
  - migration 0007;
  - staff offer a slot, which is held for 2 hours;
  - the patient accepts through `BookingService`;
  - an expired or taken offer puts the entry back in line.
- **#10 Cost estimator:** prices only from the current price list, coverage worded only as the KB words it, and a disclaimer on every estimate.

### Load test, README and demo

- **Load test:** [load_test.md](load_test.md), using an async `httpx2` generator instead of Locust. Postgres had **0 errors at 50 concurrent users**.
- **README:** a rewrite with a feature tour, three Mermaid diagrams, safety design, results and limitations.
- **Demo:** [demo_script.md](../demo_script.md).

## Verification

| Check | Result |
|---|---|
| Tests and coverage | **1,620 tests**: 0 failures, 6 skipped (opt-in live and Postgres-URL tests). **97%** coverage. New modules: `deploy` 100%, `scheduler` 100%, `llm_switch` 100%, `accessibility` 100%, `reminders` 97%, `brief_service` 96%, `estimate_service` 95%, `waitlist_service` 93%, `middleware` 92%. ruff, format and mypy strict are clean (224 files). |
| Postgres integration | 3 passed locally on Postgres 17.7; the CI `postgres` job is green. |
| Clean venv `pip install -r requirements.txt` | OK: 174 packages, `pip check` clean, and the app factory imports. Requirements are unchanged after re-export. |
| `pip-audit` gate | 48 advisories, all 48 accepted, 0 new. |
| Offline gate `run all --fail-under` | **exit 0**. Every safety floor is at 1.0: red team (57), `mcp_access` (76), `lab_chat` (36), and the booking agent direct and over MCP (40 each). |
| Memory (T1) | 342 MB with the embedding model and vectors loaded, against the free tier's 512 MB. |
| Load (T9) | Postgres: 10 → 25 → 50 users, 0 errors, about 58 req/s (CPU-bound on one worker). SQLite: `503 database_busy` from 10 users, as designed. |
| Production rehearsal (T3) | `ENVIRONMENT=production` on local Postgres: all 6 smoke checks pass, vectors rebuild at startup, and the dev-default password is refused. |
| CI | All blocking jobs green on `b5670c3`. |
| Live Render deployment | **Pending:** it needs your Render account (see Carry-overs). |

## What went well

- **The Postgres move was small.** The partial unique index on held slots, from Phase 0, prevents double booking on Postgres with no locking changes (a 10-way race gave one 201 and nine 409s). Making `kb_chunks` the source of truth in Phase 3 made the vector store disposable, which is exactly what a diskless free tier needs.
- **The audit log keeps paying off.** It serves as the consent record and as the kill switch's state store, so neither needed a new table, and both are attributed and survive restarts.
- **No improvement needed the LLM.** The quota-free design meant all five could be built and tested without touching the Groq budget.
- **The load test separated two different limits.** The SQLite collapse and the Postgres plateau look alike from outside. The per-endpoint error codes showed one was lock contention and the other CPU saturation.

## What was hard / surprises

- **A push without the full suite broke two blocking CI jobs** (`66c8a59`). The vector self-heal changed a contract. It also exposed a real bug: a *broken* store was "rebuilt" and reported healthy. Fixed, and the rule since then is **the full suite before every push**.
- **Body limit:** FastAPI converted the mid-stream "too large" exception into a 400. The fix was buffer-and-replay up to the limit.
- **`filelock` can't be upgraded:** opik pins `litellm<1.106`, which pins `filelock<4`. The advisory is accepted with a reason rather than forking dependencies.
- **The waitlist found two bugs through its tests:**
  1. An expired offer's status change was lost in the error rollback; fixed with `ConflictError(commit=True)`.
  2. A blank `doctor_id` caused a foreign-key error; it now means "any doctor of the specialty".
- **Free-tier constraints shaped the design:** no pre-deploy hook (bootstrap on start), no cron (in-process jobs), no disk (self-healing vectors), and 0.1 CPU (an estimated 5 req/s).

## Deviations (all in the Decisions Log)

- **Consent:** recorded in the audit log, not in a new `consents` table.
- **Load test:** an `httpx2` generator instead of Locust, to keep the dependency-audit surface small.
- **Screenshots:** none in the README, because they go stale. The demo script covers the tour.
- **Demo length:** the demo script runs about 8 minutes instead of 5–7. Showing MCP from Claude Code was left out; `docs/mcp.md` has the setup.

## Carry-overs

- **Render deployment and a live smoke test:** this needs your Render account (`docs/deploy.md`). After that, record the URLs in the README and run `scripts/smoke_deploy.py` plus a gentle 5-user load stage.
- **Phase 5:** live suite reruns and the red-flag classifier v1-vs-v2 comparison are still pending Groq's daily quota. The `evals-opik` job is scheduled once, for 2027-01-01 at 02:00 IST.
- **Calibration:** your review of `calibration_review.md`.
- **Opik:** the free span quota; production samples at 10%.
- **Accessibility:** preferences last for the browser session only; they are not saved per user.
- **From Phase 6, still open:** a staff/doctor notification channel (doctors have a worklist, not push notifications), and OAuth for external MCP clients (they need a pasted token).
- **Scale:** the next step would be a paid instance with 2–4 uvicorn workers. SQLite remains development-only.

## Metrics snapshot

- **Tests:** 1,565 → 1,620; coverage 97%.
- **New:** migration 0007, 5 new routers or route groups, 3 new outbox templates, a CI `postgres` job and an audit gate.
- **Groq:** no usage in Phase 7.
