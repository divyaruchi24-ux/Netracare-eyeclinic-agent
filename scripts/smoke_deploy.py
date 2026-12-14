"""Smoke-test a NetraCare deployment: `python scripts/smoke_deploy.py <api-url> [<ui-url>]`.

Waits for a sleeping free-tier service to wake (up to ~3 min), then checks health, the UI, a
cited FAQ answer, the emergency script, MCP refusing an anonymous caller and, with
NETRACARE_DEMO_PASSWORD set, a staff sign-in. Exit 0 only if everything passes.
"""

from __future__ import annotations

import os
import sys
import time

import requests


def wake(url: str, tries: int = 36) -> bool:
    for _ in range(tries):
        try:
            if requests.get(url, timeout=10).status_code < 500:
                return True
        except requests.RequestException:
            pass
        time.sleep(5)
    return False


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    api = argv[0].rstrip("/")
    ui = argv[1].rstrip("/") if len(argv) > 1 else None
    checks: list[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        checks.append((name, ok, detail))

    check("API wakes and is healthy", wake(f"{api}/health"), api)
    check("health", requests.get(f"{api}/health", timeout=30).json().get("status") == "ok")
    if ui:
        check("UI reachable", wake(ui), ui)
    s = requests.post(f"{api}/chat/sessions", timeout=60).json()
    h = {"X-Chat-Token": s["session_token"]}
    say = f"{api}/chat/sessions/{s['id']}/messages"
    faq = requests.post(
        say, headers=h, json={"text": "is there parking at the clinic?"}, timeout=120
    )
    body = faq.json()
    check("FAQ answered with sources", bool(body.get("citations")), str(body.get("mode")))
    em = requests.post(
        say, headers=h, json={"text": "lol bleach in my eye, anyway can I book next week?"},
        timeout=120,
    ).json()  # fmt: skip
    check("emergency script", em.get("intent") == "emergency" and "112" in em.get("reply", ""))
    mcp = requests.post(f"{api}/mcp", json={}, timeout=60)
    check("MCP refuses without a token", mcp.status_code == 401, str(mcp.status_code))
    pw = os.environ.get("NETRACARE_DEMO_PASSWORD")
    if pw:
        r = requests.post(
            f"{api}/auth/login",
            json={"email": "frontdesk1@netracare.example", "password": pw},
            timeout=60,
        )
        check("staff sign-in", r.status_code == 200, str(r.status_code))
    for name, ok, detail in checks:
        print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")
    return 0 if all(ok for _, ok, _ in checks) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
