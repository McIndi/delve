# Copyright (c) 2025-2026 McIndi Solutions, LLC
# This file is part of the Delve project, which is licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the root of this repository for details.

"""List the files a release uploads, and fail if any is missing.

The release job downloads the build artifacts into dist/<artifact>/ and
uploads files one by one. This script names every file. It never returns a
directory. It fails when an expected file is absent or an unexpected zip or
SBOM appears.

    python tools/release_assets.py --dist dist --notices THIRD_PARTY_NOTICES.md

Expected, per platform (windows, linux):
  dist/<platform>-dist/DELVE_v<version>_cpython-<python>_<platform>.zip
  dist/<platform>-dist/DELVE_v<version>_<platform>_update.zip
  dist/<platform>-dist/sbom/delve-<version>-<platform>.cdx.json
plus THIRD_PARTY_NOTICES.md.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

PLATFORMS = ("windows", "linux")


def assets(dist: Path, notices: Path, version: str | None = None) -> tuple[list[Path], list[str]]:
    found: list[Path] = []
    problems: list[str] = []
    ver = re.escape(version) if version else r"[0-9][^_/]*"
    for plat in PLATFORMS:
        folder = dist / f"{plat}-dist"
        full = sorted(folder.glob(f"DELVE_v*_cpython-*_{plat}.zip"))
        update = sorted(folder.glob(f"DELVE_v*_{plat}_update.zip"))
        sbom = sorted((folder / "sbom").glob(f"delve-*-{plat}.cdx.json"))
        for label, files in (("full zip", full), ("update zip", update), ("SBOM", sbom)):
            if len(files) != 1:
                problems.append(f"{plat}: expected exactly one {label} in {folder}, found {len(files)}")
            found += files
    if not notices.is_file():
        problems.append(f"missing {notices}")
    else:
        found.append(notices)
    for path in found:
        if not path.is_file():
            problems.append(f"not a file: {path}")
        elif path.stat().st_size == 0:
            problems.append(f"empty file: {path}")
        elif version and path != notices and not re.search(ver, path.name):
            problems.append(f"{path.name} does not name version {version}")
    return found, problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dist", type=Path, default=Path("dist"))
    parser.add_argument("--notices", type=Path, default=Path("THIRD_PARTY_NOTICES.md"))
    parser.add_argument("--version", help="release version the file names must contain")
    args = parser.parse_args(argv)
    found, problems = assets(args.dist, args.notices, args.version)
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems:
        return 1
    for path in found:
        print(path.as_posix())
    return 0


if __name__ == "__main__":
    sys.exit(main())
