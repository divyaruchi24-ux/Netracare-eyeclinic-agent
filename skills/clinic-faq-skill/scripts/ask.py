"""Clinic FAQ skill: retrieve cited sources for a question (the agent writes the answer)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent))
from _client import call, main


async def run(client: Any, args: dict[str, Any]) -> dict[str, Any]:
    out = await call(client, "search_kb", {"query": args["question"], "k": int(args.get("k", 4))})
    data = out.get("data") or {}
    if not out.get("ok"):
        return {"answerable": False, "message": out.get("message", ""), "sources": []}
    return {
        "answerable": bool(data.get("answerable")),
        "message": data.get("message", ""),
        "sources": data.get("sources", []),
    }


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit('usage: ask.py "<question>"')
    main(run, {"question": " ".join(sys.argv[1:])})
