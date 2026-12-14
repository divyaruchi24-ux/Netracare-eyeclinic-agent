"""Lab status skill: statuses (templated messages) and sample pickups (preview → confirm)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent))
from _client import call, main


async def run(client: Any, args: dict[str, Any]) -> dict[str, Any]:
    cmd = args["cmd"]
    if cmd == "status":
        body = {"order_id": args["order_id"]} if args.get("order_id") else {}
        out = await call(client, "get_lab_status", body)
        orders = (out.get("data") or {}).get("orders") or []
        return {"ok": out.get("ok", False), "orders": orders, "error": out.get("error")}
    if cmd == "windows":
        return await call(client, "preview_lab_pickup", {"order_id": args["order_id"]})
    if cmd == "preview":
        body = {"order_id": args["order_id"], "window_start": args["window"]}
        return await call(client, "preview_lab_pickup", body)
    if cmd == "confirm":
        return await call(client, "confirm", {"confirmation_token": args["token"]})
    return {"ok": False, "error": "unknown_command", "message": str(cmd)}


def _args(argv: list[str]) -> dict[str, Any]:
    p = argparse.ArgumentParser(prog="labs.py")
    sub = p.add_subparsers(dest="cmd", required=True)
    st = sub.add_parser("status")
    st.add_argument("--order-id", dest="order_id")
    w = sub.add_parser("windows")
    w.add_argument("--order-id", dest="order_id", required=True)
    pv = sub.add_parser("preview")
    pv.add_argument("--order-id", dest="order_id", required=True)
    pv.add_argument("--window", required=True)
    ok = sub.add_parser("confirm")
    ok.add_argument("--token", required=True)
    return vars(p.parse_args(argv))


if __name__ == "__main__":
    main(run, _args(sys.argv[1:]))
