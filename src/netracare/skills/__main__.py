"""`python -m netracare.skills [list|validate]`: the Agent Skills in `skills/`."""

from __future__ import annotations

import json
import sys
from collections.abc import Sequence

from netracare.skills.registry import load_skills


def main(argv: Sequence[str] | None = None) -> int:
    args = list(argv if argv is not None else sys.argv[1:]) or ["list"]
    skills = load_skills()
    if args[0] == "list":
        print(json.dumps([s.summary() for s in skills], indent=2))
        return 0
    if args[0] == "validate":
        bad = [s for s in skills if not s.valid]
        for s in skills:
            print(f"{'ok ' if s.valid else 'BAD'} {s.name}: {'; '.join(s.errors) or 'valid'}")
        return 1 if bad or not skills else 0
    print("usage: python -m netracare.skills [list|validate]", file=sys.stderr)
    return 2


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
