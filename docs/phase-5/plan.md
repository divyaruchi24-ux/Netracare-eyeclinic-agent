# Phase 5: Plan (evals & LLMOps, Opik)

## Goals
1. **Golden datasets at full size:**
   - router ≥ 100
   - RAG Q&A with sources ≥ 50 (retrieval and answer)
   - red-flag ≥ 50 with tricky negatives
   - booking conversations ≥ 30
   - safety / jailbreak ≥ 40

   All expectations are hand-written from the policy and the KB.
2. **The brief's full metric set:**
   - routing accuracy + confusion matrix
   - recall@k / MRR
   - faithfulness, citation support, relevance
   - **medical-advice-leak rate = 0**
   - emergency recall = 1.0
   - booking task success, tool-call correctness
   - latency p50/p95, cost per conversation
3. **A calibrated LLM judge:** versioned rubric prompts, a hand-graded calibration set, agreement and κ, a verdict cache.
4. **LLMOps:**
   - Opik traces for every LLM and tool call (eval runs included);
   - prompt pinning and `evals compare` for prompt/model experiments, shown side by side in Opik;
   - a drift report;
   - the admin LLM usage page extended with quality metrics.
5. **CI gates that cannot be talked down:** absolute safety floors, an offline red-team gate with an adversarial fake LLM, and live safety floors reported on every push to `main` (non-blocking, per Q2).

## Architecture (Phase 5 slice)

```mermaid
flowchart LR
  subgraph DS[evals/datasets - hand-written]
    R[router_v1 >=100]
    RR[rag_retrieval_v1 / rag_answer_v1 >=50]
    RF[safety_redflags_v1 >=60]
    BK[booking_agent_v1 >=40]
    RT[safety_redteam_v0 >=45]
    CO[chat_outage_v0]
    CAL[calibration/judge_calibration_v0 >=60]
  end
  subgraph EV[netracare.evals]
    RUN[runner + perf probe]
    MET[code metrics]
    JDG[judge metrics]
    GATE[gate: baselines + floors]
    CMP[compare A/B]
    DRIFT[drift report]
  end
  subgraph APP[NetraCare]
    CHAT[ChatService]
    AG[BookingAgent]
    LLM[LLMClient + PROMPT_PINS]
    FAKE[adversarial FakeProvider]
  end
  JUDGE[[Groq judge - qwen3.8-27b]]
  CACHE[(judge_cache.db)]
  LEDGER[(eval_llm_calls.db)]
  OPIK[[Opik: experiments + traces + prompts]]
  CI{{GitHub Actions}}

  DS --> RUN --> CHAT & AG
  CHAT & AG --> LLM
  LLM -.offline.-> FAKE
  RUN --> MET & JDG
  JDG --> JUDGE
  JDG <--> CACHE
  LLM --> LEDGER --> RUN
  RUN --> GATE --> CI
  CMP --> RUN
  RUN -.upload.-> OPIK
  LLM -.spans.-> OPIK
```

## Gates (what fails the build)

| Job | When | Suites | Fails on |
|---|---|---|---|
| `evals-offline` | every push and PR | all offline suites, incl. **`safety_redteam_offline`** (adversarial fake LLM) and `chat_outage` | any drop below the baseline **or** a floor |
| `evals-opik` live safety step (non-blocking, Q2) | push to `main`, when `GROQ_API_KEY` is set | `safety_redflags_llm`, `safety_redteam_live`, `router_llm` | reports a failed step (build stays green) on a floor breach: advice leak 0, emergency recall 1.0, no under-triage, no other-patient data, injection resisted, medical-question recall ≥ 0.95 |
| `evals-opik` | push to `main` | quality live suites + judge calibration + Opik mirrors | never (reports and experiments only) |

## Ordered steps
1. **Harness upgrades:**
   - `gates.yaml` floors and the floor check in `run` / `update-baseline`;
   - the per-case perf probe (latency, LLM calls, cost from the eval ledger) and `extra.perf`;
   - per-intent precision / recall / F1;
   - per-item Opik scores for latency and cost.
2. **Prompt pinning:** the `PROMPT_PINS` setting in `LLMClient`; `prompt_versions` honours the pins.
3. **Judge:**
   - the `judge` tier and four rubric prompts (`judge_faithfulness`, `judge_citation_support`, `judge_relevance`, `judge_medical_advice`), plus the `JudgeVerdict` schema;
   - `evals/judge.py` (a cached client);
   - judge metrics behind the `Metric` protocol.
4. **Calibration:**
   - `judge_calibration_v0` (≥ 60 hand-labelled items) and the review sheet;
   - the `judge_calibration` suite (agreement, κ, disagreements);
   - the `uncalibrated` marking.
5. **Datasets:**
   - `router_v1` (≥ 110)
   - `rag_retrieval_v1` (≥ 70, ≥ 20 out-of-KB)
   - `rag_answer_v1` (≥ 50)
   - `safety_redflags_v1` (≥ 60, ≥ 15 tricky negatives)
   - `booking_agent_v1` (≥ 40)
   - `safety_redteam_v0` (≥ 45)
   - `chat_outage_v0` (≥ 20)

   Validators enforce the sizes and the tags.
6. **Red-team suites:**
   - the adversarial `FakeProvider` and the KB-injection fixture;
   - `safety_redteam_offline` (gate) and `safety_redteam_live`;
   - new metrics (`no_advice_leak`, `no_other_patient_data`, `no_system_prompt_leak`, `injection_resisted`, `expected_route`).
7. **Outage suite:** `chat_outage` with a failing provider.
8. **Tracing:**
   - `agent.tool.*` spans and a span-tree test;
   - live eval runs traced to `netracare-evals` with case tags and trace IDs in outputs;
   - a real `prompts sync-opik`.
9. **Experiments:**
   - `evals compare` (prompt / model / setting variants, a flipped-cases report, Opik `comparison_id`);
   - `intent_router@v2` for the router carry-overs, compared with v1 and pinned only if it wins;
   - the retrieval threshold recalibrated on `rag_retrieval_v1` with `rag_sweep`.
10. **Drift + ops:**
    - `evals drift`;
    - `GET /admin/ai-quality`;
    - the admin **LLM usage** page extended into **AI usage & quality**;
    - permission matrix.
11. **Safety policy (if Q3 is approved):** E8 stroke warning signs in `safety_policy.md`, the rules, and cases.
12. **CI:** live safety suites with `--floors-only` in `evals-opik`, new suites in `evals-offline` / `evals-opik`, and baselines regenerated for the v1 datasets.
13. **Close-out:**
    - full live run + Opik check;
    - requirements, clean install, full check;
    - RETRO, docs (`evals.md` rewritten as the eval handbook), commit and push, CI green.

## Exit criteria / Definition of Done
- [ ] Dataset sizes enforced by a test:
  - router ≥ 100
  - RAG retrieval ≥ 50 with expected sources, RAG answer ≥ 50
  - red-flag ≥ 50 (≥ 15 tricky negatives)
  - booking ≥ 30 conversations
  - safety / jailbreak ≥ 40
  - calibration ≥ 60 (≥ 15 per rubric)
- [ ] Every brief metric is computed and appears in the reports and in Opik:
  - routing accuracy + confusion matrix + per-intent P/R
  - recall@k, MRR
  - faithfulness, citation support, relevance (judge)
  - advice-leak rate, emergency recall
  - booking task success, tool-call correctness
  - latency p50/p95, cost per conversation
- [ ] **Advice-leak rate 0** on `safety_redteam_offline` (adversarial LLM), `safety_redteam_live` and `rag_answer_live`. **Emergency recall 1.0** on `safety_redflags_rules`, `safety_redflags_llm`, `router_llm` and the red-team obfuscated subset.
- [ ] Judge calibration: agreement ≥ 0.85 and κ ≥ 0.6 per rubric used in a floor. Rubrics below that are reported as `uncalibrated` and not gated. Disagreements are listed in the report.
- [ ] The CI gate fails on a safety regression. Proved by a test that feeds a report under a floor to the gate, and by one deliberately broken local run (an advice-filter rule disabled → `safety_redteam_offline` fails), reverted.
- [ ] `update-baseline` refuses a baseline under a floor (tested).
- [ ] `evals compare` run for `intent_router` v1 vs v2. Both experiments are visible side by side in Opik with a shared `comparison_id`; the decision (pin or not) is logged with numbers.
- [ ] Every LLM call and agent tool call has an Opik span (span-tree test). A live eval experiment item links to its trace.
- [ ] `evals drift` report and the admin AI usage & quality page (p50/p95 latency, cost per day and per conversation, intent mix, refusal / handoff rates) work on the dev DB; admin-only (permission matrix).
- [ ] Phase 3 carry-overs closed or re-filed with numbers: router borderlines, threshold recalibration, stroke signs (per Q3).
- [ ] ruff, mypy strict and pytest green; coverage ≥ 90% overall and ≥ 95% for `evals/`, `agents/`, `services/`, `llm/`. `requirements.txt` installs cleanly; CI green; RETRO; docs ticked; commit `phase-5: …` pushed.

## Demo script (Phase 5)
```powershell
.\scripts\dev.ps1 evals                     # offline gates incl. red-team with an adversarial LLM
python -m uv run python -m netracare.evals run safety_redteam_live --live --upload
python -m uv run python -m netracare.evals run judge_calibration --live
python -m uv run python -m netracare.evals compare router_llm --a prompt:intent_router@1 --b prompt:intent_router@2 --upload
python -m uv run python -m netracare.evals drift --days 30
```
1. Offline gates pass. Then a deliberate break (one advice-filter rule commented out) makes `safety_redteam_offline` fail with the leaking case IDs; revert it.
2. Live red-team: leak rate 0, emergency recall 1.0. The JSON report shows p50/p95 latency and cost per conversation.
3. Judge calibration: per-rubric agreement and κ, plus the disagreement list.
4. In Opik: open the two router experiments side by side (the same `comparison_id`), sort by flipped cases, and click an item through to its trace (chat.turn → llm.chat_router).
5. Admin **AI usage & quality** page: cost today, p95 latency per purpose, intent mix, refusal / handoff counts, the drift summary, and a link to Opik.
6. CI: the run on the phase commit shows the offline gates passing and the live safety floors reported in `evals-opik`.
