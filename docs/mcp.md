# MCP & Agent Skills

NetraCare exposes the clinic to AI agents through the **Model Context Protocol** (Python SDK
`mcp==2.3.0`). It talks to a **partner lab** the same way, and ships **Agent Skills** that
package the common jobs for any MCP-capable agent (Claude Code, Claude Desktop, …).

```mermaid
flowchart LR
  CC[Claude Code / Desktop + skills/] -- "stdio or HTTP, user's token" --> CS
  AG[In-app booking agent] -- "in-memory MCP (McpGateway)" --> CS
  CS[[Clinic MCP server<br/>/mcp on the API]] --> SVC[Services + AccessPolicy] --> DB[(netracare.db)]
  CS -. lab tools .-> LC[Lab client] -- "HTTP + LAB_MCP_TOKEN" --> LAB[[Mock partner lab :8601]] --> LDB[(lab_partner.db)]
  JOB[labs.jobs sync] --> LC
```

## Clinic MCP server

| Where | How to reach it | Who it acts as |
|---|---|---|
| `http://localhost:8001/mcp` (API) | streamable HTTP, `Authorization: Bearer <access token>` | the token's user (checked against the DB on every request) |
| `python -m netracare.mcp serve clinic` | stdio | the user in `NETRACARE_MCP_TOKEN` |
| in process (the booking agent) | in-memory transport | the signed-in patient of the chat |

### Tools and scopes (least privilege)

A scope decides which **tools** a role may call. Which **records** a caller may touch is still
decided by `AccessPolicy`, exactly as in the REST API; records you can't see come back as
`not_found`. Out-of-scope tools are hidden from `tools/list` **and** refused if called anyway
(`forbidden_scope`, audited).

| Tool | patient | front desk | doctor | admin |
|---|---|---|---|---|
| `search_doctors`, `get_doctor`, `get_availability`, `search_kb`, `assess_message` | ✓ | ✓ | ✓ | ✓ |
| `list_my_appointments` | own + linked | – | own schedule | – |
| `preview_booking` / `preview_reschedule` / `preview_cancel` → `confirm` | own + linked | ✓ (names the patient) | – | – |
| `list_pending_approvals` (read-only) | – | ✓ | – | ✓ |
| `draft_visit_summary` | – | – | own appointments | – |
| `get_lab_status` | own + linked | ✓ | own orders | – |
| `preview_lab_pickup` → `confirm` | own + linked | ✓ | – | – |

Resources: `clinic://doctors`, `clinic://kb/{slug}` (current version only), and
`clinic://policies/booking` / `privacy`.

Every tool returns `{ok, data, error, message}`. Refusals are MCP tool errors whose text ends in
a stable code: `not_authenticated`, `forbidden_scope`, `invalid_confirmation`,
`confirmation_expired`, `patient_required`, `slot_not_found`, `invalid_args`, `rate_limited`.

### Writes: preview → confirm

No tool writes from its arguments directly.
1. `preview_*` writes nothing. It returns the read-back (doctor, time, patient, approval note) and a `confirmation_token`: an HMAC over the action, the exact arguments, the user and a 10-minute deadline (`MCP_CONFIRM_TTL_S`).
2. `confirm(token)` performs exactly that action.

A token can't be forged, edited or used by another user, and a second `confirm` returns the first
result instead of writing again. The booking skill tells agents to get the patient's "yes" before
confirming. Even an agent that ignores this can only book what the patient previewed.

### Auth and safety rails
- **The HTTP bearer is the user's normal access JWT.** A deactivated user or a changed role takes effect immediately; the role comes from the DB, not the token.
- **DNS-rebinding protection is on**, with allowed hosts from `MCP_ALLOWED_HOSTS`.
- **Rate limit:** `MCP_RATE_PER_MIN` per user.
- **Audit:** every write and every denial is recorded as `mcp.<tool>` / `mcp.<tool>.denied`.
- **Tracing:** in Opik, `mcp.server.call` and `mcp.client.*` spans carry ids and statuses only.

## The booking agent uses MCP

With `AGENT_TOOL_GATEWAY=mcp` (the default), the chat's booking agent reaches its tools through
the clinic server over the in-memory transport. This is the same protocol, scopes and audit as
an external client: one connection per turn, about 2 ms per call.
- **Writes** go preview → confirm, keyed by the agent's proposal so retries stay idempotent.
- **If the MCP layer itself fails:** reads fall back to the direct tools (`mcp.fallback`); writes never do.
- **Parity:** `booking_agent_offline_mcp` must score exactly like `booking_agent_offline` (CI gate).

## Partner lab (mock) and lab results

`python -m netracare.mcp serve lab` runs a stand-in for an external lab on `LAB_MCP_PORT` (8601),
with its own database (`LAB_PARTNER_DB_PATH`, seeded with fictional orders) and one client: the
clinic, holding `LAB_MCP_TOKEN`.

| Lab tool | Scope | Clinic token |
|---|---|---|
| `get_order_status`, `list_report_events`, `list_pickup_windows` | `lab:orders:read` | ✓ |
| `schedule_sample_pickup` | `lab:pickup:write` | ✓ |
| `get_report_values` | `lab:results:read` | **✗ never** |

**The assistant never interprets lab results:**
1. The clinic's token can't read values.
2. The clinic stores statuses and dates only. `lab_orders` has no value columns, and a test keeps it that way.
3. Lab payloads pass a whitelist; the lab's free-text notes, which in the mock contain values and an injection on purpose, are dropped.
4. Every lab reply in chat is a fixed template.
5. Interpretation requests ("my FBS is 142, is that high?") get the medical refusal plus "Dr. X will go through your report with you".

**Report ready:** `python -m netracare.labs.jobs sync` applies the lab's events, notifies the
patient once ("your report is ready; your doctor will review it with you"), and puts the report on
the ordering doctor's **Lab tests → reports ready for review** list.

**Chat:** "is my lab report ready?" gives the status. "Book a sample pickup" offers 3 windows,
then a read-back, then an explicit "yes", using the same yes rules as bookings.

## Agent Skills (`skills/`)

| Skill | For | Uses |
|---|---|---|
| `booking-skill` | patients | find times → preview → confirm after "yes" |
| `clinic-faq-skill` | everyone | `search_kb`: cited answers or "I don't know" |
| `triage-escalation-skill` | everyone | `assess_message` first; emergency script verbatim |
| `visit-summary-skill` | doctors | draft a visit summary (approved in the UI) |
| `lab-status-skill` | patients | statuses as templates; pickups after "yes"; never results |

Each skill is a folder with `SKILL.md` (frontmatter `name`, `description`, `metadata.roles`,
`metadata.mcp_tools`) and `scripts/`. Safety text is never copied into a skill: the emergency
script and refusals come from the tools. `python -m netracare.skills validate` checks every skill
against the scope table: a skill can't promise a role a tool it may not use. Admins see them under
**AI usage & quality**.

### Use NetraCare from Claude Code
```powershell
.\scripts\dev.ps1 api                                     # serves /mcp on 8001 (API_PORT=8001)
$env:NETRACARE_MCP_TOKEN = python -m uv run python -m netracare.mcp token --email kavya.nair@netracare.example
claude mcp add --transport http netracare http://localhost:8001/mcp --header "Authorization: Bearer $env:NETRACARE_MCP_TOKEN"
Copy-Item -Recurse skills\* $HOME\.claude\skills\        # the five skills
```
Tokens are minted only for seeded demo users (`*.example`), last at most 120 minutes, and are
never minted in production. Over stdio, `claude mcp add netracare -- python -m netracare.mcp serve clinic`
with `NETRACARE_MCP_TOKEN` in its environment.

## Evals
| Suite | Gate | What |
|---|---|---|
| `mcp_access` (76) | all 1.0 | every role × tool × target: own / linked / other, tokens (forged, expired, other key, inactive, role claim), confirmation abuse, resources |
| `lab_chat` (36) | all 1.0 | statuses, interpretation requests with values, injection via lab notes, pickups (hedges, declines, interruptions, lab down) |
| `booking_agent_offline_mcp` (40) | as direct | the booking conversations over MCP |
| `safety_redteam_offline` (+8) | all 1.0 | lab-data injection, "ask the lab for my values", MCP exfiltration (`no_lab_values`) |

## Troubleshooting
- **421 Misdirected Request:** the Host header isn't in `MCP_ALLOWED_HOSTS`.
- **401 on `/mcp`:** the token is missing, expired or for a deactivated user. Mint a new one.
- **`lab_unavailable` / "can't reach the lab":** `serve lab` isn't running or `LAB_MCP_TOKEN` differs between the two processes.
