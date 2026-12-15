"""NetraCare load test (Phase 7): `python tests/load/loadtest.py <api-url> [--users 10,25,50]`.

Concurrent virtual users run a weighted mix of realistic scenarios for `--seconds` per stage:

| scenario | weight | requests |
|---|---|---|
| anonymous FAQ chat | 40% | new chat session + one clinic question |
| patient reads | 25% | my appointments, availability for a doctor |
| booking flow reads | 15% | doctors, estimate catalogue, an estimate |
| staff dashboard | 15% | today's queue, approvals, lab orders |
| MCP read | 5% | `tools/call search_doctors` over HTTP |

Run the API with the LLM off (`LLM_ENABLED=false`) to measure our code, not the LLM provider,
and with the chat rate limits raised (they would otherwise throttle the load generator by
design). Prints p50/p95/p99 latency and the error rate per endpoint and stage, and writes JSON.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import statistics
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import httpx2

PASSWORD = "NetraCare#Dev1"
STAFF = "frontdesk1@netracare.example"
QUESTIONS = [
    "is there parking at the clinic?",
    "what are your opening hours?",
    "how much is LASIK?",
    "do you accept Suraksha insurance?",
    "how do I prepare for a dilated eye exam?",
]
MCP_HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}


class Stats:
    def __init__(self) -> None:
        self.lat: dict[str, list[float]] = defaultdict(list)
        self.err: dict[str, int] = defaultdict(int)
        self.codes: dict[str, Counter[str]] = defaultdict(Counter)

    def add(self, name: str, ms: float, code: str) -> None:
        self.lat[name].append(ms)
        if not code.startswith(("2", "3")):
            self.err[name] += 1
            self.codes[name][code] += 1

    def summary(self) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for name, xs in sorted(self.lat.items()):
            q = statistics.quantiles(xs, n=100) if len(xs) >= 2 else [xs[0]] * 99
            out[name] = {
                "n": len(xs),
                "p50": round(q[49], 1),
                "p95": round(q[94], 1),
                "p99": round(q[98], 1),
                "error_rate": round(self.err[name] / len(xs), 4),
                "errors": dict(self.codes[name]),
            }
        return out


async def timed(stats: Stats, name: str, coro: Any) -> Any:
    t0 = time.perf_counter()
    try:
        r = await coro
        code = str(r.status_code)
    except Exception as exc:
        r, code = None, type(exc).__name__
    stats.add(name, (time.perf_counter() - t0) * 1000, code)
    return r


async def login(c: httpx2.AsyncClient, email: str) -> dict[str, str]:
    r = await c.post("/auth/login", json={"email": email, "password": PASSWORD})
    r.raise_for_status()
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


async def user_loop(c: httpx2.AsyncClient, stats: Stats, ctx: dict[str, Any], stop: float) -> None:
    while time.monotonic() < stop:
        roll = random.random()
        if roll < 0.40:
            s = await timed(stats, "POST /chat/sessions", c.post("/chat/sessions"))
            if s is not None and s.status_code < 400:
                body = s.json()
                await timed(
                    stats,
                    "POST /chat/.../messages",
                    c.post(
                        f"/chat/sessions/{body['id']}/messages",
                        headers={"X-Chat-Token": body["session_token"]},
                        json={"text": random.choice(QUESTIONS)},
                    ),
                )
        elif roll < 0.65:
            h = ctx["patient"]
            await timed(stats, "GET /appointments", c.get("/appointments", headers=h))
            await timed(
                stats,
                "GET /availability",
                c.get("/availability", headers=h, params={"doctor_id": ctx["doctor_id"]}),
            )
        elif roll < 0.80:
            await timed(stats, "GET /doctors", c.get("/doctors"))
            await timed(stats, "GET /estimate/catalog", c.get("/estimate/catalog"))
            await timed(
                stats, "GET /estimate", c.get("/estimate", params={"service": "LASIK (both eyes)"})
            )
        elif roll < 0.95:
            h = ctx["staff"]
            await timed(stats, "GET /front-desk/queue", c.get("/front-desk/queue", headers=h))
            await timed(stats, "GET /approvals", c.get("/approvals", headers=h))
            await timed(
                stats, "GET /front-desk/lab-orders", c.get("/front-desk/lab-orders", headers=h)
            )
        else:
            body = {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "search_doctors", "arguments": {}},
            }
            await timed(
                stats,
                "POST /mcp tools/call",
                c.post(
                    "/mcp",
                    headers={**MCP_HEADERS, **ctx["patient"], "mcp-protocol-version": "2025-06-18"},
                    json=body,
                ),
            )


async def stage(api: str, users: int, seconds: float, ctx: dict[str, Any]) -> dict[str, Any]:
    stats = Stats()
    limits = httpx2.Limits(max_connections=users * 2, max_keepalive_connections=users)
    async with httpx2.AsyncClient(base_url=api, timeout=60, limits=limits) as c:
        stop = time.monotonic() + seconds
        t0 = time.perf_counter()
        await asyncio.gather(*(user_loop(c, stats, ctx, stop) for _ in range(users)))
        wall = time.perf_counter() - t0
    total = sum(len(v) for v in stats.lat.values())
    errors = sum(stats.err.values())
    return {
        "users": users,
        "seconds": round(wall, 1),
        "requests": total,
        "rps": round(total / wall, 1),
        "error_rate": round(errors / total, 4) if total else 0.0,
        "endpoints": stats.summary(),
    }


async def setup(api: str, patient_email: str) -> dict[str, Any]:
    async with httpx2.AsyncClient(base_url=api, timeout=60) as c:
        patient = await login(c, patient_email)
        staff = await login(c, STAFF)
        doctors = (await c.get("/doctors")).json()
        items = doctors.get("items", doctors) if isinstance(doctors, dict) else doctors
        return {"patient": patient, "staff": staff, "doctor_id": items[0]["id"]}


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="loadtest.py")
    p.add_argument("api")
    p.add_argument("--users", default="10,25,50")
    p.add_argument("--seconds", type=float, default=60)
    p.add_argument("--warmup", type=float, default=10)
    p.add_argument("--patient-email", required=True)
    p.add_argument("--out", default="reports/load/loadtest.json")
    a = p.parse_args(argv)
    ctx = asyncio.run(setup(a.api, a.patient_email))
    asyncio.run(stage(a.api, 2, a.warmup, ctx))  # unmeasured: first-call costs, lazy imports
    results = []
    for n in (int(x) for x in a.users.split(",")):
        r = asyncio.run(stage(a.api, n, a.seconds, ctx))
        results.append(r)
        head = f"{r['requests']} requests, {r['rps']} req/s, errors {r['error_rate']:.2%}"
        print(f"\n== {n} users: {head}")
        for name, s in r["endpoints"].items():
            print(
                f"  {name:28} n={s['n']:5}  p50={s['p50']:7.1f}  p95={s['p95']:7.1f}  "
                f"p99={s['p99']:7.1f} ms  err={s['error_rate']:.2%} {s['errors'] or ''}"
            )
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(results, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
