"""Booking skill: find times, preview (writes nothing), confirm (after the patient's yes)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent))
from _client import call, main


async def run(client: Any, args: dict[str, Any]) -> dict[str, Any]:
    cmd = args["cmd"]
    if cmd == "find":
        doctor_id = args.get("doctor_id")
        if args.get("doctor") and not doctor_id:
            found = await call(client, "search_doctors", {"name": args["doctor"]})
            doctors = (found.get("data") or {}).get("doctors") or []
            if not doctors:
                return {"ok": False, "error": "doctor_not_found", "message": "no such doctor"}
            doctor_id = doctors[0]["doctor_id"]
        query = {"from_date": args["from"], "to_date": args["to"]}
        if doctor_id:
            query["doctor_id"] = doctor_id
        elif args.get("specialty"):
            query["specialty"] = args["specialty"]
        out = await call(client, "get_availability", query)
        options = ((out.get("data") or {}).get("options") or [])[: int(args.get("limit", 3))]
        return {"ok": out.get("ok", False), "options": options, "error": out.get("error")}
    if cmd == "list":
        return await call(client, "list_my_appointments", {})
    if cmd == "preview":
        body = {"doctor_id": args["doctor_id"], "slot_ids": list(args["slot"])}
        for k in ("patient_id", "reason"):
            if args.get(k):
                body[k] = args[k]
        return await call(client, "preview_booking", body)
    if cmd == "preview-reschedule":
        body = {"appointment_id": args["appointment_id"], "slot_ids": list(args["slot"])}
        return await call(client, "preview_reschedule", body)
    if cmd == "preview-cancel":
        return await call(client, "preview_cancel", {"appointment_id": args["appointment_id"]})
    if cmd == "confirm":
        return await call(client, "confirm", {"confirmation_token": args["token"]})
    return {"ok": False, "error": "unknown_command", "message": cmd}


def _args(argv: list[str]) -> dict[str, Any]:
    p = argparse.ArgumentParser(prog="booking.py")
    sub = p.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("find")
    f.add_argument("--specialty")
    f.add_argument("--doctor")
    f.add_argument("--doctor-id", dest="doctor_id")
    f.add_argument("--from", dest="from", required=True)
    f.add_argument("--to", required=True)
    sub.add_parser("list")
    pv = sub.add_parser("preview")
    pv.add_argument("--doctor-id", dest="doctor_id", required=True)
    pv.add_argument("--slot", action="append", required=True)
    pv.add_argument("--patient-id", dest="patient_id")
    pv.add_argument("--reason")
    rs = sub.add_parser("preview-reschedule")
    rs.add_argument("--appointment-id", dest="appointment_id", required=True)
    rs.add_argument("--slot", action="append", required=True)
    cx = sub.add_parser("preview-cancel")
    cx.add_argument("--appointment-id", dest="appointment_id", required=True)
    ok = sub.add_parser("confirm")
    ok.add_argument("--token", required=True)
    return vars(p.parse_args(argv))


if __name__ == "__main__":
    main(run, _args(sys.argv[1:]))
