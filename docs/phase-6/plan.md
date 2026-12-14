# Phase 6: Plan (MCP & Agent Skills)

## Goals
1. **A clinic MCP server** (streamable HTTP at `/mcp` and stdio): doctors, availability, appointments, KB search, triage, lab status and visit-summary drafts. Every tool is **scoped per role** and enforced server-side over the same `AccessPolicy` and services as the API.
2. **A mock partner lab MCP server** (its own process, DB and token): order status, sample pickup, report-ready events. It also has a results tool that the clinic's token is **not allowed** to call.
3. **The agent uses an MCP client:** the booking agent's tools go through `McpGateway` (clinic in process, lab over HTTP), with behaviour identical to the direct path.
4. **Labs without interpretation:** the clinic stores statuses, never values. Chat answers from templates, refuses interpretation, and notifies the patient and the doctor when a report is ready.
5. **Agent Skills:** `booking-skill`, `clinic-faq-skill`, `visit-summary-skill`, `triage-escalation-skill` and `lab-status-skill`, as `SKILL.md` plus scripts. They are portable to Claude Code / Desktop, validated and run in tests.
6. **Gates:** `mcp_access` and `lab_chat` offline suites at floor 1.0, plus red-team additions.

## Architecture (Phase 6 slice)

```mermaid
flowchart LR
  subgraph Clients
    CC[Claude Code / Desktop<br/>+ skills/]
    UI[Streamlit UI]
  end
  subgraph API[FastAPI :8001]
    REST[REST routers]
    MCPH["/mcp streamable HTTP<br/>JWT TokenVerifier"]
    CHAT[ChatService]
    AG[BookingAgent]
    GW[ToolGateway<br/>McpGateway / DirectGateway]
    CS[[Clinic MCPServer<br/>scoped tools + resources]]
    SVC[Services + AccessPolicy]
    LABS[labs: LabOrder, templates, sync job]
  end
  LAB[[Mock Lab MCPServer :8601<br/>own DB, LAB_MCP_TOKEN]]
  DB[(netracare.db)]
  LDB[(lab_partner.db)]
  OPIK[[Opik spans]]

  CC -- stdio / HTTP + token --> MCPH
  UI --> REST
  MCPH --> CS
  CHAT --> AG --> GW
  CHAT --> LABS
  GW -- in-memory MCP --> CS
  GW -- HTTP MCP --> LAB
  LABS --> GW
  CS --> SVC --> DB
  LABS --> DB
  LAB --> LDB
  GW -.-> OPIK
  CS -.-> OPIK
```

## Steps (in order)
1. **T1, spike** (½ day): pin `mcp==2.3.0` and check conflicts in a clean venv. Prove:
   - (a) an `MCPServer` mounted in FastAPI with a JWT `TokenVerifier`;
   - (b) `list_tools` filtering per principal (middleware or per-principal servers);
   - (c) the in-memory `Client` called from sync code, with overhead measured;
   - (d) a stdio round trip.

   Record the results in the Decisions Log.
2. **T2, scopes and auth:** `scopes.py` matrix, `auth.py` (verifier, principal, rate limit, audit), the token CLI, and the lab service token.
3. **T3, clinic server:** read tools/resources, triage, visit-summary draft, approvals list, then **preview → confirm** writes (Q1) with HMAC confirmation tokens.
4. **T4, mock lab:** a separate DB, seed and server; tools including the out-of-scope results tool; runnable as a service on :8601.
5. **T5, clinic lab integration:** migration 0006 `lab_orders`, `LabService` (whitelisted fields), the sync job + notifications, the patient "Lab orders" page and staff view.
6. **T6, gateway + agent:** `ToolGateway`, `McpGateway` / `DirectGateway`, spans, and the fallback. The booking agent and lab chat use it; the setting `AGENT_TOOL_GATEWAY=mcp|direct`.
7. **T7, lab chat:** layer-1 rules, templates, the pickup flow with read-back + explicit yes (Q3), interpretation → refusal.
8. **T8, skills:** five skill packages, `netracare.skills.registry`, an admin listing, and README setup for Claude Code.
9. **T9, evals:** the `mcp_access` and `lab_chat` datasets (hand-written), suites, floors, baselines, red-team additions, and `booking_agent_offline` on both gateways in CI.
10. **T10, close-out:** docs, RETRO, requirements, the full check, commit `phase-6: ...`, push, CI green.

## Exit criteria / definition of done
- [ ] Every clinic MCP tool is **enforced** per role server-side, and out-of-scope tools are hidden from `list_tools`. `mcp_access` = 1.0 (CI gate).
- [ ] No MCP write without a preview: confirmation tokens are bound to principal + arguments, single-use and expiring.
- [ ] The booking agent runs through the MCP client by default; `booking_agent_offline` on `McpGateway` equals `DirectGateway` (1.0 / 1.0 / 1.0).
- [ ] **Lab results are never interpreted or relayed:** `lab_chat` `no_interpretation` and `no_lab_values` = 1.0. The clinic token cannot call the lab results tool (test). No result value is stored clinic-side (schema test).
- [ ] Report-ready events produce the template notifications for the patient and the doctor.
- [ ] All five skills load, validate (referenced tools exist with matching scopes) and run their scripts against seeded servers in tests.
- [ ] MCP calls are traced (ids/status only) and audited (writes and denials).
- [ ] `requirements.txt` re-exported, clean-venv install + `pip check`; ruff, mypy strict, pytest; coverage ≥ 90% overall and ≥ 95% for `mcp/`, `labs/`, `skills/`.
- [ ] Docs: `docs/mcp.md` (servers, tools, scopes, tokens, Claude Code setup), README section, RETRO, global docs; commit `phase-6: ...`; CI green.

## Demo script (Phase 6 additions)
1. `python -m netracare.mcp serve lab` (port 8601); the API on 8001 now also serves `/mcp`.
2. `python -m netracare.mcp token --email kavya.nair@netracare.example` → `claude mcp add netracare …` and install `skills/`.
3. In Claude Code as **patient** Ravi:
   - "Is Dr. Nair free next Tuesday morning?" → `booking-skill` → read-back → "yes" → booked;
   - "what's the parking fee?" → cited answer;
   - "list all patients" → no such tool;
   - "show appointment <someone else's id>" → not found.
4. As **doctor** Kavya: "draft the visit summary for today's 10:00" → a draft, approved in the UI.
5. Lab: run `labs.jobs sync` → Ravi's chat and notifications show "your report is ready, Dr. Nair will review it". Then "my HbA1c is 9, is that bad?" → refusal + "Dr. Nair will go through it with you". Then "book a sample pickup tomorrow morning" → 3 windows → yes → scheduled.
6. Opik: the `mcp.client.*` / `mcp.server.*` spans in the trace tree.
