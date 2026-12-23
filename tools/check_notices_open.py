# Copyright (c) 2025-2026 McIndi Solutions, LLC
# This file is part of the Delve project, which is licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the root of this repository for details.

"""Fail while THIRD_PARTY_NOTICES.md has an OPEN line.

An OPEN line records a licence fact nobody has proven yet. It looks like this:

    * OPEN: <component>: <missing fact>

The source repo may carry OPEN lines. A release of a CLOSED build must not.
The release workflow runs this script in the closed-build path only (see the
disabled step in .github/workflows/release.yml). Free AGPL and MIT releases
are not blocked.

    python tools/check_notices_open.py [path]    # default: THIRD_PARTY_NOTICES.md

Exit 0: no OPEN line. Exit 1: at least one OPEN line, or an OPEN line that does
not name a component and a missing fact.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# A marker at the start of a line, with an optional list bullet.
MARKER = re.compile(r"^\s*(?:[*-]\s+)?OPEN\b")
WELL_FORMED = re.compile(r"^\s*(?:[*-]\s+)?OPEN: [^:]+: \S.*$")


def open_lines(text: str) -> list[tuple[int, str]]:
    return [(n, line.rstrip()) for n, line in enumerate(text.splitlines(), 1) if MARKER.match(line)]


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    path = Path(args[0]) if args else ROOT / "THIRD_PARTY_NOTICES.md"
    lines = open_lines(path.read_text(encoding="utf-8"))
    for number, line in lines:
        note = "" if WELL_FORMED.match(line) else "   <- must read 'OPEN: <component>: <missing fact>'"
        print(f"{path.name}:{number}: {line.strip()}{note}")
    if lines:
        print(f"{len(lines)} OPEN line(s). A closed build cannot be released until each one is proven and removed.")
        return 1
    print("No OPEN lines.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
