# Phase 7: Plan (hardening, improvements, polish, deployment)

## Goals
1. **Deployable:** a Render blueprint (`render.yaml`) for the native Python runtime, following the path you choose in Q1 (default A: free web services + Render Postgres), with pre-deploy migrations and a one-command reseed. Live URLs smoke-tested (A/B).
2. **Hardened:**
   - a security review with every finding fixed or accepted;
   - a dependency audit;
   - security headers;
   - a runtime LLM kill switch and budget alerts;
   - Opik trace sampling;
   - consent capture.
3. **Measured under load:** a Locust load test (LLM stubbed) with p50/p95 and error rate per endpoint mix, written up as a report.
4. **The picked improvements** (default 1 accessibility, 6 reminders and prep, 8 doctor handoff brief), each with tests and evals or UI tests.
5. **Portfolio polish:** the README rewritten with architecture diagrams, a screenshot tour and results; a demo video script.

## Architecture (deployment, path A)

```mermaid
flowchart LR
  U[Browser] --> UI[Render web service: Streamlit UI]
  CC[Claude Code + skills] -- "HTTPS /mcp + token" --> API
  UI -- HTTPS --> API[Render web service: FastAPI API + /mcp<br/>mock lab in demo mode]
  API --> PG[(Render Postgres free 1 GB)]
  API --> GROQ[[Groq]]
  API -.sampled spans.-> OPIK[[Opik Cloud]]
  GH[GitHub main] -- auto-deploy after CI --> API & UI
```

## Steps (in order)
1. **T1, spike:**
   - measure the API's resident memory with every feature on (fastembed + Chroma + MCP) against the 512 MB limit, and decide on lite retrieval;
   - run migrations and the API smoke tests on Postgres (local Postgres via a portable install, or CI's service container);
   - record both in the Decisions Log.
2. **T2, Postgres-capable app:**
   - the DB layer and migrations work on both engines (the write-lock semantics map to `SELECT … FOR UPDATE` / transaction isolation);
   - a Postgres LangGraph checkpointer (or a documented reset on restart);
   - KB vectors rebuilt at startup from `kb_chunks`, or BM25-only.

   CI gets a Postgres job (migrations + API tests).
3. **T3, deployment:**
   - `render.yaml` (API, UI, DB);
   - a production settings profile, with startup refusing unsafe secrets (already exists);
   - `scripts/render_build.sh` and pre-deploy `alembic upgrade head`;
   - reseed command;
   - a "waking up" UI message;
   - an in-process mock-lab demo mode;
   - `docs/deploy.md` with your click-by-click checklist.
4. **T4, security review:**
   - `docs/security.md` checklist;
   - `pip-audit` in CI;
   - security headers middleware;
   - CORS from settings;
   - request size limits;
   - log/trace PII spot-check script;
   - token lifetimes review;
   - consent capture (registration + chat banner, stored with a timestamp).
5. **T5, ops hardening:** a runtime LLM kill switch (admin toggle and setting), 80% daily-budget alert to staff, `OPIK_SAMPLE_RATE`, and a faster test hash profile.
6. **T6–T8, improvements (Q2):** each with service + API + UI + tests (+ eval cases where behaviour matters).
7. **T9, load test:** a load generator (httpx2, not Locust: see Decisions Log), a local run report, and a run against the deployment if live.
8. **T10, polish:** README rewrite with diagrams and screenshots, `docs/demo_script.md`, global docs.
9. **T11, close-out:**
   - requirements, the full check, the offline gate, a Postgres CI job;
   - deploy and smoke-test the live URLs (A/B);
   - RETRO, commit `phase-7: ...`, push, CI green.

## Exit criteria / definition of done
- [ ] `docs/security.md` checklist complete; every finding fixed or accepted with a reason; `pip-audit` clean or exceptions documented.
- [ ] Load-test report with p50/p95 and error rate per scenario; no 5xx under the target load.
- [ ] The picked improvements shipped with tests (and eval cases where behaviour matters); all existing gates still green.
- [ ] README with architecture diagrams, a feature tour, eval results and limitations; `docs/demo_script.md`.
- [ ] `render.yaml` + `docs/deploy.md`. Path A/B: live URLs smoke-tested (health, login, chat FAQ, emergency script, booking read, MCP 401 without token). Path C: a production-settings run verified locally.
- [ ] Requirements re-exported, clean-venv install; ruff, mypy strict and pytest green; coverage ≥ 90%; CI green (including the Postgres job for A).

## Demo script outline (full version in T10)
1. Patient: a clinic question with citations → "lol bleach in my eye, can I book?" → emergency script → a booking with HITL.
2. Front desk: approve with edit → the patient is notified.
3. Doctor: today's handoff brief (#8) → visit summary draft → lab worklist.
4. Admin: AI usage & quality, skills, kill switch.
5. Claude Code: skills over MCP, a least-privilege refusal.
6. CI: gates and evals; the live nightly job.
