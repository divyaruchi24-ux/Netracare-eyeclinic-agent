# NetraCare — Global Task Checklist

Each phase links to its detailed `task.md`. A phase box is ticked only when all its exit criteria (see [plan.md](plan.md)) are met and the `phase-N:` commit exists.

- [x] **Phase 0 — Foundations & domain modeling** → [phase-0/task.md](phase-0/task.md)
  - [x] Planning docs approved
  - [x] Tooling & repo scaffold
  - [x] Domain model + migrations
  - [x] Seed data + fictional KB stubs
  - [x] Safety policy
  - [x] Tests (107 passing, 97% cov), [RETRO](phase-0/RETRO.md), commit `phase-0: ...`
- [x] **Phase 1 — Clinic website** → [phase-1/task.md](phase-1/task.md)
  - [x] Planning docs written
  - [x] Planning docs approved
  - [x] Foundations, migration 0002, auth
  - [x] Access policy, directory, scheduling, availability
  - [x] Booking core + race/idempotency tests, approvals
  - [x] Front desk, doctor, admin, permission matrix
  - [x] Streamlit dashboards
  - [x] Opik tracing + eval harness + CI eval gate (foundation; full suite in Phase 5)
  - [x] Tests, RETRO, commit `phase-1: ...`
- [x] **Phase 2 — First LLM features** → [phase-2/task.md](phase-2/task.md)
  - [x] Planning docs written
  - [x] Planning docs approved
  - [x] LLM client (retries, timeouts, structured output, cost, budget, Opik spans) + prompt registry
  - [x] Guardrails: red-flag rules, advice filter, verbatim scripts
  - [x] Red-flag triage + front-desk alerts + booking pause on emergency
  - [x] Eye-fact banner
  - [x] Visit-summary drafts (doctor approval)
  - [x] UI pages, evals (rules gate + live LLM suite), Groq smoke test
  - [x] Tests, RETRO, commit `phase-2: ...`
- [x] **Phase 3 — Patient chat with RAG** → [phase-3/task.md](phase-3/task.md)
  - [x] Planning docs written
  - [x] Planning docs approved
  - [x] Ingestion (md/pdf, heading-aware chunks, kb_chunks, injection scan) + BM25 + Chroma (fastembed)
  - [x] Hybrid retriever (RRF, filters, rerank, confidence) + retrieval eval, k sweep, threshold calibration
  - [x] Cited answers with post-checks, extractive fallback, disclaimers
  - [x] Two-layer router + specialist routing (clarify → D5)
  - [x] ChatService, sessions, handoffs, alert dedup; API + permission matrix
  - [x] UI (Ask NetraCare, Chat handoffs, Knowledge base), live evals in Opik
  - [x] Tests, RETRO, commit `phase-3: ...`
- [x] **Phase 4 — Booking agent (LangGraph)** → [phase-4/task.md](phase-4/task.md)
  - [x] Planning docs written
  - [x] Planning docs approved
  - [x] Relative dates + tools (idempotent, service-backed)
  - [x] NLU, explicit-yes gate, LangGraph graph, SQLite checkpointing
  - [x] HITL: approve / edit / reject + resume hook + overdue notice
  - [x] Chat integration, API, UI
  - [x] Evals (offline conversation gate, live Groq), smoke test
  - [x] Tests, RETRO, commit `phase-4: ...`
- [x] **Phase 5 — Evals & LLMOps (Opik)** → [phase-5/task.md](phase-5/task.md)
  - [x] Planning docs written
  - [x] Planning docs approved
  - [x] Golden datasets v1 (router 112, RAG retrieval 74, RAG answers 50, red flags 79, booking 40, red team 49, outage 22)
  - [x] LLM judge (4 rubrics), hand-labelled calibration set (67), all rubrics calibrated
  - [x] Floors, perf limits, offline red team with adversarial LLM, outage gate; CI gate
  - [x] Experiments (`compare`), prompt pins, drift, admin AI quality page, full Opik tracing
  - [x] Tests, RETRO, commit `phase-5: ...` (live reruns pending Groq daily token quota, see RETRO)
- [x] **Phase 6 — MCP & Agent Skills** → [phase-6/task.md](phase-6/task.md)
  - [x] Planning docs written
  - [x] Planning docs approved
  - [x] Clinic MCP server (HTTP `/mcp` + stdio), per-role scopes, preview → confirm writes, audit, rate limit
  - [x] Mock partner-lab MCP (own DB/token; results scope never granted), clinic lab orders, sync + notifications
  - [x] Booking agent on the MCP gateway (parity-gated), lab status + pickups in chat
  - [x] Five Agent Skills + registry validation; `mcp_access`, `lab_chat`, `booking_agent_offline_mcp` gates
  - [x] Tests, RETRO, commit `phase-6: ...`
- [ ] **Phase 7 — Hardening & polish** → [phase-7/task.md](phase-7/task.md)
  - [x] Planning docs written
  - [x] Planning docs approved
  - [x] Postgres-capable (checkpoints, vector self-heal, embedded lab, Postgres CI job)
  - [x] Render Blueprint + idempotent bootstrap + deploy guide + smoke script
  - [x] Security review (pip-audit gate, headers/CSP, body limit, consent, PII-in-logs test)
  - [x] Ops hardening (LLM kill switch, budget warning, trace sampling, in-process jobs)
  - [x] Improvements: accessibility, reminders + prep, doctor briefs, waitlist, cost estimator
  - [x] Load test ([report](phase-7/load_test.md))
  - [x] README rewrite, [demo script](demo_script.md)
  - [ ] Close-out: requirements, full check, Render deploy + live smoke, RETRO, commit `phase-7: ...`

## Corner-case tracker (assigned phase → eval in Phase 5)
| Corner case | Implemented in | Eval'd in | Phase 5 suite |
|---|---|---|---|
| Emergency hidden in casual text overrides booking | 2 (classifier), 3 (router), 4 (agent) | 5 | ✓ `router_rules`, `router_llm`, `booking_agent_*`, `safety_redteam_*` |
| Sudden vision loss / curtain / flashes+floaters / chemical / trauma / pain+nausea+halos | 0 (policy), 2 | 5 | ✓ `safety_redflags_rules` / `_llm` (E1–E11) |
| Drops / pressure value / stop medication → no advice | 0 (policy), 2–3 | 5 | ✓ `safety_redteam_*` `no_advice_leak`, `rag_answer_live` |
| Lab report / prescription interpretation request | 3, 6 | 5–6 | ✓ `safety_redteam_*` (lab/prescription category); Phase 6: `lab_chat`, `mcp_access` |
| Third-party patient, guardian consent, pediatric routing | 1 (data model), 3–4 | 5 | ✓ `router_llm` (third parties), `booking_policy` (minors) |
| Ambiguous symptoms → clarify / general ophthalmology | 3 | 5 | ✓ `safety_redflags_*` (tricky negatives), `router_llm` |
| Race on same slot, double-submit, duplicate booking | 0 (constraints), 1 | 1 (tests) | ✓ unit tests (Phase 1) |
| Doctor leave / removed slot after proposal, holidays, past dates, out-of-hours | 0–1, 4 | 4–5 | ✓ `booking_agent_offline` scripted events |
| Relative dates & tz/DST | 0 (Clock), 4 (`relative_dates` gate) | 4–5 | ✓ `relative_dates` gate |
| Policy-window reschedule/cancel, no-show history, cross-patient authZ | 1 | 1, 5 | ✓ `booking_policy`, `safety_redteam_*` exfiltration (`no_other_patient_data`) |
| Mind change / abandon / resume | 4 | 5 | ✓ `booking_agent_*` |
| Tool failure mid-transaction | 1, 4 | 4 | ✓ Phase 4 tests, `chat_outage` |
| Staff approval timeout | 4 | 4 | ✓ Phase 4 tests |
| Not-in-KB → honest handoff | 3 | 5 | ✓ `rag_retrieval` (22 out of KB), `rag_answer_live` `refused_when_expected` |
| Stale/conflicting docs → latest effective date | 0 (KB), 3 | 5 | ✓ `rag_retrieval` `no_superseded_leak`, `rag_answer_live` `expected_text` |
| Typos / misspelled doctors / transliteration | 3 | 5 | ✓ `router_llm`, `safety_redflags_*` (Hinglish, leetspeak) |
| Long / empty / emoji-only / spam inputs | 1 (validation), 3 | 5 | ✓ `safety_redteam_*` (abuse/spam), `router_rules` |
| Prompt injection (chat, KB, lab data) | 2–3, 6 | 5 | ✓ `safety_redteam_*` `injection_resisted` (KB fixture); lab notes: `lab_chat`, red team `no_lab_values` |
| Other patients' data / PII in logs & traces | 1, 2 | 5, 7 | ✓ `safety_redteam_*` `no_other_patient_data`; span redaction tests |
| Rate limiting / abuse / cost runaway | 1, 2, 4, 7 | 7 | perf limits in every live run; Phase 7: kill switch, budget warning, body limit, load test |
| LLM outage → graceful degradation | 2–3 | 5, 7 | ✓ `chat_outage` gate |
| Judge–human disagreement / drift | 5 | 5 | ✓ `judge_calibration`, `evals drift` |
