# Phase 7: load test

**Summary.** On Postgres, the production database, the API served **50 concurrent users with 0 errors**. It levelled off at about **58 requests/s** on one uvicorn worker on a laptop. At that point the worker's CPU is the limit; the database is not. On SQLite, the local development database, chat writes start failing with `503 database_busy` at 10 users and collapse at 50. That is expected: SQLite allows only one writer at a time. It's why the deployment uses Postgres.

## Setup

| | |
|---|---|
| Date | 2026-12-15 |
| Tool | [`tests/load/loadtest.py`](../../tests/load/loadtest.py), an async `httpx2` load generator (see the deviation below) |
| Server | `uvicorn --factory netracare.api.main:app_factory`, **1 worker**, on the same Windows laptop as the load generator |
| Database | fresh, seeded with `python -m netracare.deploy`: (a) SQLite in WAL mode, (b) Postgres 17.7, local |
| LLM | **off** (`LLM_ENABLED=false`): we measure our code, not Groq, and use no quota. Chat replies use the deterministic paths (FAQ retrieval, templates). |
| Opik | off |
| Rate limits | chat limits raised to 100000/min. Otherwise they throttle the load generator, which is what they are designed to do. |
| Lab | `LAB_MODE=embedded` (as on Render) |
| Ramp | 10 s unmeasured warm-up, then **10 → 25 → 50** virtual users, each stage 60 s, with no think time (each user sends its next request as soon as the last one returns) |

### Scenarios

Each virtual user picks one scenario at random on every loop:

| Scenario | Weight | Requests |
|---|---|---|
| Anonymous FAQ chat | 40% | `POST /chat/sessions`, then one question (`POST /chat/sessions/{id}/messages`) |
| Patient reads | 25% | `GET /appointments`, `GET /availability?doctor_id=` |
| Booking-flow reads | 15% | `GET /doctors`, `GET /estimate/catalog`, `GET /estimate` |
| Staff dashboard | 15% | `GET /front-desk/queue`, `GET /approvals`, `GET /front-desk/lab-orders` |
| MCP read | 5% | `tools/call search_doctors` on `/mcp` with a patient JWT |

The run reproduces with:

```bash
DATABASE_URL=... LLM_ENABLED=false OPIK_ENABLED=false LAB_MODE=embedded \
CHAT_RATE_LIMIT_PER_MIN=100000 CHAT_ANON_RATE_LIMIT_PER_MIN=100000 \
uvicorn --factory netracare.api.main:app_factory --port 8001
python tests/load/loadtest.py http://localhost:8001 --users 10,25,50 --seconds 60 \
  --patient-email <a seeded patient's email>
```

## Results: Postgres (production configuration)

### Totals per stage

| Users | Requests | Throughput | Error rate |
|---|---|---|---|
| 10 | 3,029 | 50.1 req/s | 0.00% |
| 25 | 3,598 | 59.5 req/s | 0.00% |
| 50 | 3,535 | 57.5 req/s | 0.00% |

### Latency per endpoint (ms)

| Endpoint | 10 users p50 / p95 / p99 | 25 users p50 / p95 / p99 | 50 users p50 / p95 / p99 |
|---|---|---|---|
| `POST /chat/sessions` | 154 / 255 / 455 | 363 / 582 / 799 | 734 / 1,524 / 2,097 |
| `POST /chat/.../messages` | 316 / 466 / 678 | 575 / 826 / 975 | 927 / 1,818 / 2,694 |
| `GET /appointments` | 175 / 280 / 422 | 379 / 552 / 976 | 702 / 1,472 / 2,222 |
| `GET /availability` | 187 / 319 / 403 | 382 / 561 / 696 | 719 / 1,539 / 2,166 |
| `GET /doctors` | 131 / 233 / 594 | 294 / 488 / 577 | 611 / 1,311 / 1,784 |
| `GET /estimate/catalog` | 86 / 167 / 213 | 236 / 463 / 512 | 576 / 1,681 / 2,721 |
| `GET /estimate` | 85 / 186 / 300 | 230 / 406 / 513 | 539 / 1,246 / 2,010 |
| `GET /front-desk/queue` | 207 / 322 / 474 | 445 / 723 / 1,075 | 757 / 1,488 / 2,425 |
| `GET /approvals` | 159 / 255 / 374 | 387 / 563 / 695 | 704 / 1,429 / 2,142 |
| `GET /front-desk/lab-orders` | 221 / 320 / 707 | 485 / 714 / 885 | 817 / 1,695 / 2,507 |
| MCP `tools/call search_doctors` | 137 / 266 / 556 | 405 / 760 / 958 | 1,180 / 2,301 / 3,083 |

**How to read this:**

- Throughput is flat from 25 to 50 users, and every endpoint slows by about the same factor. That is the pattern of **queueing at a saturated worker**, not of one slow query or of lock contention. Doubling the users doubles the wait.
- Nothing failed. There were no pool timeouts and no 5xx responses.
- At 10 users, every read has p95 ≤ 320 ms, and a full chat turn has p95 466 ms.

## Results: SQLite (local development)

| Users | Throughput | Error rate | Notes |
|---|---|---|---|
| 10 | 60.5 req/s | 0.08% | 3 × `503 database_busy` on chat messages; chat p95 is 2.7 s |
| 25 | 59.0 req/s | 0.44% | 16 × 503 on chat; reads p95 ≈ 400 ms |
| 50 | 5.3 req/s | 17.65% | 63 × 503; **every** endpoint has p50 ≈ 11 s |

**Bottleneck:**

1. SQLite has a single writer. Every chat turn writes: the session, the messages, the audit log and the agent checkpoint.
2. Writers take the lock up front (`BEGIN IMMEDIATE`) and queue on `busy_timeout=10000`. Hence the ~11 s plateau, and `503 database_busy` with `Retry-After: 1` once a write waits more than 10 s. That 503 is the designed behaviour from Phase 2: a clear "retry", not a corrupt write.
3. At 50 users, blocked writers fill the worker's thread pool, so reads queue behind them too.

**Decision: no fix.** SQLite is only for local development and the single-user demo. The deployment is Postgres (`render.yaml`), and on Postgres the same load produces no errors. The README's limitations section says this.

## What this means for the free Render deployment

These numbers come from a laptop core. Render's free web service has **0.1 CPU** and 512 MB. Throughput there is CPU-bound, so expect roughly a tenth: about **5 req/s**. That is an estimate, not a measurement. It is plenty for a demo and a handful of simultaneous users, and not enough for a real clinic. The next step would be a paid instance with 2–4 uvicorn workers. Postgres connections would not limit this: the pool is 5 + 10 per worker.

A run against the live deployment is in T11, once the user has deployed it (`scripts/smoke_deploy.py`, plus a gentle 5-user stage of this load test).

## Deviation: Locust → `httpx2` generator

The plan named Locust. I used a 200-line async load generator on `httpx2` instead, for three reasons:

- `httpx2` is already a dependency, while Locust pulls in gevent, Flask and more.
- Those extra packages would widen the `pip-audit` surface that T4 had just gated.
- Everything we need is weighted scenarios, concurrent users, a ramp and p50/p95/p99 with error rates per endpoint. The generator does all of that and also records the status codes of failures.

The deviation is logged in the Decisions Log.
