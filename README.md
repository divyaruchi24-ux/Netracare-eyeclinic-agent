# NetraCare

AI front desk & care coordination agent for **NetraCare**, a *fictional* 5-doctor eye clinic.

> All clinic, doctor and patient data in this repository is fictional. The assistant never gives medical advice — see [docs/safety_policy.md](docs/safety_policy.md).

## Quick start

```powershell
python -m pip install --user uv
.\scripts\dev.ps1 install   # uv sync
copy .env.example .env      # then fill in secrets (never commit .env)
.\scripts\dev.ps1 models    # once: download the embedding models (~150 MB) into ./models
.\scripts\dev.ps1 reseed    # fresh DB: migrate + demo data + index the knowledge base
.\scripts\dev.ps1 check     # ruff + mypy + pytest
.\scripts\dev.ps1 api       # http://localhost:8000/docs
.\scripts\dev.ps1 ui        # http://localhost:8501 (Streamlit; talks to the API)
.\scripts\dev.ps1 evals     # offline eval suites + regression gate
.\scripts\dev.ps1 groq-smoke # live Groq check (needs GROQ_API_KEY)
```

Demo logins use `SEED_DEFAULT_PASSWORD`: `admin@netracare.example`, `frontdesk1@netracare.example`, and `kavya.nair@netracare.example` (a doctor). You can also register a new patient in the UI.

**AI features (Groq):** set `GROQ_API_KEY` in `.env` for the red-flag classifier, the daily eye-fact banner and visit-summary drafts. Without a key everything still works safely: triage runs on the deterministic rules, the banner shows a reviewed static fact, and doctors write summaries by hand. Spend is capped at `DAILY_LLM_BUDGET_USD` (1.50) and `MONTHLY_LLM_BUDGET_USD` (20); prices live in `config/model_pricing.yaml`, prompts in `prompts/` (`python -m netracare.llm.prompts list`). Admins see usage under **AI usage**.

**Patient chat (Ask NetraCare):** answers questions from the clinic's own documents in `kb/` with numbered sources. Retrieval is hybrid: BM25 keyword search plus `BAAI/bge-small-en-v1.5` embeddings (fastembed, CPU, no torch) in Chroma, fused with Reciprocal Rank Fusion. Superseded documents, such as last year's price list, are never cited. Questions the knowledge base can't answer get an honest "I don't know" and a front-desk handoff. Medical questions get the safety policy's refusal and the right specialist, and emergencies get the verbatim escalation script, before any AI call. Logged-out visitors can chat too. After editing `kb/`, run `.\scripts\dev.ps1 ingest` or use **Knowledge base → Re-index** as admin. Transcripts older than 90 days are removed with `python -m netracare.services.chat_retention purge`.

**Booking agent:** signed-in patients can book, move, cancel and list appointments in **Ask NetraCare** ("book me with Dr. Nair next Friday morning"). The agent is a LangGraph state machine that offers 3 free times, then shows a fixed summary and books only after an explicit "yes". Code, not the AI, decides what counts as a yes. Requests the clinic policy sends for approval go to the front desk's **Approvals** page, where staff can approve, **edit** (another time) or reject; the patient sees the decision in the chat. Conversations survive restarts (checkpoints in `AGENT_CHECKPOINT_PATH`). Run `python -m netracare.agents.booking.jobs overdue` on a schedule to tell patients about approvals pending more than 4 hours.

**Evals & LLMOps (Opik):** hand-written golden datasets cover routing, retrieval, cited answers, red flags (E1–E11), booking conversations, a 49-case red team and LLM outages. `.\scripts\dev.ps1 evals` runs every offline suite against committed baselines and absolute **safety floors**: advice leak 0, emergency recall 1.0, no other patient's data, injection resisted. The red team runs against an adversarial fake LLM, so the deterministic guardrails are tested even when the model misbehaves. CI fails the build on any safety regression. Live suites (`evals-live`, `evals-safety-live`) score the real Groq models, with an LLM judge (faithfulness, citation support, relevance, medical advice) that is calibrated against 67 hand labels before it may gate anything. `compare` runs A/B prompt or model experiments; `PROMPT_PINS` pins a prompt version. `evals drift` checks the production intent mix; admins see **AI usage & quality**. Every LLM call, tool call and eval case is traced in Opik with no patient details (`OPIK_API_KEY`, `OPIK_ENABLED=true`). Groq's free tier allows about 200K tokens per day for `gpt-oss-20b`, so run the live suites one at a time. See [docs/evals.md](docs/evals.md).

**MCP & Agent Skills:** the API serves a **clinic MCP server** at `/mcp`. Its tools cover doctors, availability, appointments, KB search, triage, visit-summary drafts and lab status, and are scoped per role and checked against the same access rules as the API. Writes go **preview → confirm** with a single-use token, so no agent can book what the patient didn't see. The in-app booking agent uses this server too, over the in-memory transport. A mock **partner lab** (`python -m netracare.mcp serve lab`, port 8601, its own DB and token) provides order statuses, sample pickups and report-ready events. The clinic's token can't read result values, and the assistant never interprets results: patients hear "your report is ready, your doctor will review it". Five **Agent Skills** in `skills/` (booking, clinic FAQ, triage, visit summary, lab status) work in Claude Code. Set `LAB_MCP_TOKEN` in `.env` (any long random string) to turn labs on. See [docs/mcp.md](docs/mcp.md), which also has a 3-line Claude Code setup.

If ports 8000/8501 are taken, set `$env:API_PORT="8001"; $env:UI_PORT="8502"` before `api` / `ui`.

Docker is **optional**. `docker compose up --build` works where Docker is available, and CI builds the image, but nothing requires it.

On Linux/macOS use the equivalent `make` targets.

Planning docs live in [docs/](docs/) (global and per-phase `understanding.md`, `plan.md`, `task.md`).
