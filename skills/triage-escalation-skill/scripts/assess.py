"""Triage skill: classify a message and return the clinic's own script (verbatim)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent))
from _client import call, main


async def run(client: Any, args: dict[str, Any]) -> dict[str, Any]:
    out = await call(client, "assess_message", {"text": args["text"]})
    data = out.get("data") or {}
    if not out.get("ok"):
        # Fail safe: if triage itself fails, treat it as urgent and send to a person.
        return {
            "level": "unknown",
            "message": "I couldn't check this safely. If this is an emergency, call 112 or the "
            "NetraCare emergency line +91 80 0000 9999 now.",
            "error": out.get("error"),
        }
    return {
        "level": data.get("level"),
        "message": data.get("message"),
        "specialty": data.get("specialty"),
        "doctor_name": data.get("doctor_name"),
        "front_desk_alerted": data.get("front_desk_alerted"),
        "is_medical_question": data.get("is_medical_question"),
    }


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit('usage: assess.py "<message>"')
    main(run, {"text": " ".join(sys.argv[1:])})
