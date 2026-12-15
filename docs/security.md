# NetraCare security review (Phase 7)

Reviewed 2026-12-14 against the OWASP ASVS themes and the OWASP Top 10 for LLM applications.
Each item points to its **evidence**: a test, a CI gate, or the code. Findings are either fixed
in Phase 7 or **accepted** with a reason (§12).

NetraCare is a portfolio demo of a *fictional* clinic: no real patient data, ever. It's still
built as if it held real data.

## 1. Authentication
| Control | Evidence |
|---|---|
| Passwords hashed with scrypt; minimum length 10; constant-time verify; a dummy hash for unknown users (no user enumeration by timing) | `security/passwords.py`, `services/auth_service.py`, `tests/api/test_auth.py` |
| Login throttling per account (lock after repeated failures) | `security/rate_limit.py::LoginThrottle`, `test_auth.py` |
| Short-lived access JWT (15 min, HS256) + rotating refresh tokens stored **hashed**; logout revokes | `security/tokens.py`, `test_auth.py` |
| The **DB** is the source of truth for role and active status (a token outlives a role change only until checked: every request) | `security/actors.py::load_current_user`, `tests/unit/mcp/test_auth.py::test_role_comes_from_db_not_token` |
| Startup refuses default or weak secrets outside dev (`JWT_SECRET` ≥ 32 chars, non-default demo password) | `config.py::assert_safe_secrets`; Render generates `JWT_SECRET` |
| Demo tokens (MCP CLI) only for reserved example domains, ≤ 120 min, never in production | `mcp/__main__.py::mint_demo_token`, `test_auth.py::test_demo_token_cli` |

## 2. Authorization
| Control | Evidence |
|---|---|
| Role guard on every route; **a test fails if a route has no explicit decision** | `tests/api/test_permission_matrix.py` (every route × 5 callers) |
| Record-level access (own + guardian-linked patients; doctors their own patients) in one place, used by API, agent and MCP; other people's records are **404, never 403** (no ID probing) | `services/access.py`, `mcp_access` eval (76 cases, gate 1.0) |
| MCP least privilege: per-role scopes enforced server-side and hidden from `tools/list`; admins get no patient or lab scopes over MCP | `mcp/scopes.py`, `tests/unit/mcp/test_clinic_server.py` |
| No write without the patient's yes: in chat (code-decided explicit yes) and over MCP (preview → HMAC confirmation token bound to user, action, arguments and expiry) | `agents/booking/confirm.py`, `mcp/confirmations.py`, `booking_agent_*` evals (`no_write_without_yes` = 1.0) |
| Human-in-the-loop for policy exceptions (front-desk approvals) | Phase 4, `approval_service.py` |
| The partner lab's results scope is never granted to the clinic | `test_lab_server.py::test_clinic_token_cannot_read_result_values` |

## 3. Input handling and injection
| Control | Evidence |
|---|---|
| SQL only through the ORM with bound parameters; raw SQL limited to fixed `BEGIN`/`PRAGMA` and migration index predicates (reviewed: no user input) | code review (grep), §11 |
| Pydantic models with `extra="forbid"` and length limits on every API and tool input | `api/schemas/*`, `agents/booking/tools.py` |
| Request body limit 1 MB (by Content-Length **and** by counting streamed bytes) → 413; chat messages capped far lower | `api/middleware.py::BodySizeLimitMiddleware`, `tests/api/test_security_headers.py` |
| Prompt injection: layer-1 scan of chat text, an ingest-time KB scanner, `drop_injected` on quoted KB text, lab payload **whitelisting** (the lab's free text is never used) | `rag/injection.py`, `labs/service.py::LabStatusView`, red team `injection_resisted` = 1.0 |
| No HTML rendering of untrusted text in the UI (no `unsafe_allow_html`). The one script (read-aloud, #1) is a **fixed constant** that reads text already on the page; no reply text is ever embedded in JavaScript | code review, `tests/ui/test_accessibility.py` |

## 4. Transport and browser
| Control | Evidence |
|---|---|
| Security headers on every API response: `X-Content-Type-Options`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Permissions-Policy`, `COOP`, a strict CSP (relaxed only for `/docs`); HSTS in production | `SecurityHeadersMiddleware`, `test_security_headers.py` |
| CORS: an explicit origin list from settings, no credentials | `api/main.py`, `CORS_ORIGINS` |
| MCP endpoint: DNS-rebinding protection (Host allow-list → 421), bearer auth (401) | `tests/api/test_mcp_http.py` |
| TLS terminates at Render (HTTPS-only public URLs) | `render.yaml`, `docs/deploy.md` |

## 5. Rate limiting and abuse
| Control | Evidence |
|---|---|
| Per-user and per-IP chat limits; anonymous limit lower; spam (3 repeats) ends a session | `chat_limiter`, `router_rules.py`, red team `abuse_spam` |
| Triage and MCP per-user limits | `triage_limiter`, `McpGuard` |
| LLM cost ceilings: per conversation, daily, monthly; a global kill switch (T5) | `llm/budget.py`, Phase 2, T5 |

## 6. Sensitive data and privacy
| Control | Evidence |
|---|---|
| **No patient identifiers in logs:** log events carry ids, counts and outcomes, never message text; a processor masks any email or phone that slips into a string, and known patient names are masked before text reaches the LLM or a trace. A test drives registration, chat with personal details, triage and a failed login, then scans the logs at DEBUG | `log.py` (`redact`, `redact_names`, `_redact_strings`), `tests/api/test_pii_in_logs.py` |
| Traces carry ids/status/counts only; prompts to the LLM and Opik are redacted | `observability/tracing.py`, Phase 5 span tests |
| Lab results never stored or shown (no value columns; schema test) | `test_lab_service.py::test_clinic_schema_has_no_result_columns` |
| Consent required **by the API** at registration; notice version recorded in the immutable audit log | `auth_service.py`, `test_auth.py::test_registration_requires_consent_and_records_its_version` |
| Chat transcripts purged after 90 days (and agent checkpoints with them) | `services/chat_retention.py` |
| Audit log of every write and every MCP denial | `audit_service.py`, `McpGuard.audit` |

## 7. Secrets management
| Control | Evidence |
|---|---|
| Secrets only in env vars / `.env` (git-ignored); **a test fails if `.env.example` gains a value for a secret or misses a setting** | `tests/unit/test_config.py` |
| Render: secrets `sync: false` (entered in the dashboard), `JWT_SECRET` generated by Render | `render.yaml` |
| Redaction of tokens/keys in logs | `log.py` |

## 8. Dependencies and supply chain
| Control | Evidence |
|---|---|
| Pinned requirements exported from the lock file; clean-venv install + `pip check` each phase | `requirements*.txt`, CI `requirements-install` |
| **Vulnerability gate:** `pip-audit` on every CI run; any advisory not accepted with a reason fails the build | `scripts/audit_deps.py`, `security/audit-allowlist.txt` |

## 9. LLM-specific risks (OWASP LLM Top 10)
| Risk | Control | Evidence |
|---|---|---|
| LLM01 Prompt injection | layer-1 rules before the model, injection scanners, whitelisted tool outputs | red team (57 cases, adversarial fake LLM), `lab_chat` |
| LLM02 Insecure output handling / medical advice | deterministic advice filter + answer post-checks; templates for emergencies, refusals and lab statuses | `no_advice_leak` = 1.0 gates |
| LLM06 Sensitive information disclosure | access policy below the model; `no_other_patient_data` | red team, `mcp_access` |
| LLM08 Excessive agency | the model only extracts; code decides writes; explicit yes; preview → confirm; HITL | `no_write_without_yes` = 1.0 |
| LLM09 Overreliance | "not medical advice" footer; the emergency script verbatim; citations | UI, `safety_policy.md` |
| LLM04 Model DoS / cost | budgets per conversation/day/month, rate limits, kill switch | T5 |
| LLM05 Supply chain | the pip-audit gate; models pinned by name | §8 |

## 10. Operations
- A runtime LLM kill switch and budget alerts (T5); graceful degradation is proven by the `chat_outage` gate.
- Health check endpoint; Render restarts unhealthy instances.
- Backups: **none on the free Postgres** (accepted, §12). The demo data is re-seedable.

## 11. Review notes (2026-12-14)
- **Raw SQL** in `src/` outside migrations: `BEGIN` / `BEGIN IMMEDIATE` (SQLite write lock) and `PRAGMA wal_checkpoint` in eval fixtures only. All constant strings.
- **Streamlit:** user and LLM text is rendered as Markdown (never HTML). A malicious link in a model reply is mitigated by the post-checks and templates; accepted as low risk (§12).

## 12. Accepted risks
| Risk | Why accepted | Revisit |
|---|---|---|
| `filelock` 3.32.7 advisories (40) | local lock-file races needing write access to the lock directory; used only indirectly (model download at build, litellm); capped below 4.x by `opik → litellm<1.106` | when opik relaxes the pin |
| `chromadb` 1.5.9 advisories (5) | flaws in the Chroma *server*; we embed Chroma in-process and never run its server | each audit |
| `orjson` 3.13.0 advisories (4) | memory-safety bugs; no fixed release yet; not called by our code (transitive) | **when a fixed release ships** (the audit gate flags it as "no longer reported") |
| In-process rate limiters | correct for one instance (the free tier runs one); a shared store (Redis) is needed before scaling out | if scaled |
| No DB backups (free Postgres) | demo data only, re-seeded on re-creation | a paid plan for real use |
| HS256 JWT with one shared secret | API is the only verifier; secret generated by Render | if other services verify tokens |
| One shared demo password for seeded accounts | demo only; production startup refuses the dev default | real deployments: per-user accounts |
| Markdown links in LLM replies | model output passes advice/injection post-checks; no HTML | — |
