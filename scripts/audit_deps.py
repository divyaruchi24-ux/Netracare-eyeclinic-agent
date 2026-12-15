"""Dependency vulnerability gate: `python scripts/audit_deps.py`.

Runs pip-audit on the pinned requirements and fails on any advisory that is not in
`security/audit-allowlist.txt` (each accepted advisory is listed with its reason there). Also
reports allowlist entries that no longer apply, so the list shrinks when fixes ship.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ALLOWLIST = Path("security/audit-allowlist.txt")


def allowed() -> set[tuple[str, str]]:
    out: set[tuple[str, str]] = set()
    for line in ALLOWLIST.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            pkg, vid = line.split()[:2]
            out.add((pkg.lower(), vid))
    return out


def findings(report: dict[str, object]) -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    for dep in report.get("dependencies", []):  # type: ignore[union-attr]
        for v in dep.get("vulns", []):
            found.add((str(dep["name"]).lower(), str(v["id"])))
    return found


def main() -> int:
    cmd = [sys.executable, "-m", "pip_audit", "-r", "requirements.txt", "-r",
           "requirements-dev.txt", "--progress-spinner", "off", "-f", "json"]  # fmt: skip
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)  # noqa: S603 - fixed argv
    try:
        report = json.loads(proc.stdout)
    except json.JSONDecodeError:
        print(proc.stderr[-2000:], file=sys.stderr)
        return 2
    found, ok = findings(report), allowed()
    new = sorted(found - ok)
    stale = sorted(ok - found)
    for pkg, vid in new:
        print(f"NEW advisory: {pkg} {vid}  (fix it, or accept it with a reason in {ALLOWLIST})")
    for pkg, vid in stale:
        print(f"no longer reported (remove from the allowlist): {pkg} {vid}")
    print(f"audit: {len(found)} advisories, {len(found & ok)} accepted, {len(new)} new")
    return 1 if new else 0


if __name__ == "__main__":
    sys.exit(main())
