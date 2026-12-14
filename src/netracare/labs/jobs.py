"""`python -m netracare.labs.jobs sync`: apply partner-lab events (run on a schedule).

Report-ready events notify the patient once; the ordering doctor sees the report on their
worklist. Safe to run repeatedly (a cursor of processed lab events).
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from netracare.config import get_settings
from netracare.db.session import begin_write, make_engine, make_session_factory
from netracare.domain.clock import SystemClock
from netracare.labs.service import LabService, LabUnavailable
from netracare.mcp.lab_client import lab_port_for


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m netracare.labs.jobs")
    p.add_argument("cmd", choices=["sync"])
    p.parse_args(argv)
    settings = get_settings()
    lab = lab_port_for(settings)
    if lab is None:
        print("labs are off: set LAB_MCP_TOKEN (and run the lab: netracare.mcp serve lab)")
        return 2
    factory = make_session_factory(make_engine(settings.database_url))
    with factory() as s:
        begin_write(s)
        try:
            out = LabService(s, SystemClock(), settings, lab).sync()
        except LabUnavailable as exc:
            s.rollback()
            print(f"lab unreachable ({exc.code}); nothing changed", file=sys.stderr)
            return 1
        s.commit()
    print(f"lab sync: {out['events']} events, {out['updated']} orders updated, "
          f"{out['notified']} patients notified")  # fmt: skip
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
