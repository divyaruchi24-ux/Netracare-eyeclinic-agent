"""Visit summary skill (doctors): list your schedule, draft a summary from your notes."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent))
from _client import call, main


async def run(client: Any, args: dict[str, Any]) -> dict[str, Any]:
    if args["cmd"] == "list":
        return await call(client, "list_my_appointments", {})
    if args["cmd"] == "draft":
        out = await call(
            client,
            "draft_visit_summary",
            {"appointment_id": args["appointment_id"], "notes": args["notes"]},
        )
        if out.get("ok"):
            out["reminder"] = "Draft only: review and approve it on the Visit notes page."
        return out
    return {"ok": False, "error": "unknown_command", "message": str(args["cmd"])}


def _args(argv: list[str]) -> dict[str, Any]:
    p = argparse.ArgumentParser(prog="summary.py")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    d = sub.add_parser("draft")
    d.add_argument("--appointment-id", dest="appointment_id", required=True)
    d.add_argument("--notes", required=True)
    return vars(p.parse_args(argv))


if __name__ == "__main__":
    main(run, _args(sys.argv[1:]))
